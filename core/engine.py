import json
import logging
import os
import sys
import tempfile
import time
import traceback
import zlib
from struct import pack, unpack
from typing import Callable, Dict, List, Optional, Tuple

from core.device_info import DeviceInfo, PartitionInfo, StorageInfo
from core.gold_resolver import (
    resolve_gold_da,
    resolve_gold_kaeru,
    resolve_gold_lk,
    resolve_gold_preloader,
)
from core.logo_signer import prepare_logo_image
from core.lp_metadata import (
    LP_METADATA_GEOMETRY_SIZE,
    LP_PARTITION_RESERVED_BYTES,
    LP_TARGET_TYPE_LINEAR,
    LP_TARGET_TYPE_ZERO,
    LpMetadata,
    iter_sparse_writes,
    parse_geometry,
    parse_metadata_blob,
    parse_sparse_header,
    resize_logical_partition,
    serialize_metadata,
)

SUPPORTED_HW_CODE = 0x989
SUPPORTED_HW_SUB_CODE = 0x8A00

BOOTCTRL_OFFSET = 0x800
BOOTCTRL_SIZE = 0x20
BOOTCTRL_MAGIC = 0x42414342
BOOTCTRL_LEGACY_MAGIC = 0x42435042
RSC_WRITE_SIZE = 0x100

DA_HIGHSPEED_PID = 0x2001

# How the phone is reached on Windows. Other systems always use "auto".
CONNECTION_MODES = {
    "com": "COM port",
    "usbdk": "UsbDk",
    "auto": "Auto (UsbDk, then COM)",
}
DEFAULT_CONNECTION_MODE = "com" if sys.platform.startswith("win32") else "auto"
OPEN_PROBLEM_NOTICE_DELAY = 3.0


def parse_active_slot_from_misc(data: bytes) -> Optional[str]:
    if not data or len(data) < BOOTCTRL_OFFSET + BOOTCTRL_SIZE:
        return None

    ctrl = data[BOOTCTRL_OFFSET : BOOTCTRL_OFFSET + BOOTCTRL_SIZE]
    magic = unpack("<I", ctrl[4:8])[0]
    if magic == BOOTCTRL_MAGIC:
        stored_crc = unpack("<I", ctrl[0x1C:0x20])[0]
        calc_crc = zlib.crc32(ctrl[:0x1C]) & 0xFFFFFFFF
        if stored_crc == calc_crc:
            prio0 = ctrl[0x0C] & 0x0F
            prio1 = ctrl[0x0E] & 0x0F
            return "b" if prio1 > prio0 else "a"
        return "a"

    legacy_magic = unpack("<I", ctrl[0:4])[0]
    if legacy_magic == BOOTCTRL_LEGACY_MAGIC:
        prio0 = ctrl[0x06]
        prio1 = ctrl[0x09]
        return "b" if prio1 > prio0 else "a"

    sub = ctrl[0:4]
    if b"_b" in sub or b"slot_b" in sub or sub.startswith(b"b\x00"):
        return "b"
    if b"_a" in sub or b"slot_a" in sub or sub.startswith(b"a\x00"):
        return "a"
    return None


def build_switched_bootctrl_chunk(orig_misc_4k: bytes, target_slot: str) -> bytes:
    target_slot = (target_slot or "").strip().lstrip("_").lower()
    if target_slot not in ("a", "b"):
        raise ValueError(f"Unsupported target slot: {target_slot!r}")
    if not orig_misc_4k or len(orig_misc_4k) < BOOTCTRL_OFFSET + RSC_WRITE_SIZE:
        raise ValueError(
            f"misc buffer too small: need at least {BOOTCTRL_OFFSET + RSC_WRITE_SIZE} bytes"
        )

    chunk = bytearray(orig_misc_4k[BOOTCTRL_OFFSET : BOOTCTRL_OFFSET + RSC_WRITE_SIZE])
    orig_ctrl = chunk[0:BOOTCTRL_SIZE]
    orig_magic = unpack("<I", orig_ctrl[4:8])[0]
    orig_crc = unpack("<I", orig_ctrl[0x1C:0x20])[0]
    has_valid_ctrl = (
        orig_magic == BOOTCTRL_MAGIC
        and orig_crc == (zlib.crc32(orig_ctrl[:0x1C]) & 0xFFFFFFFF)
    )

    target_idx = 0 if target_slot == "a" else 1
    other_idx = 1 - target_idx

    if has_valid_ctrl:
        ctrl = bytearray(orig_ctrl)
    else:
        ctrl = bytearray(BOOTCTRL_SIZE)
        ctrl[8] = 1
        ctrl[9] = 2
        ctrl[0x0C + other_idx * 2] = 0x7E

    ctrl[0:4] = b"_a\x00\x00" if target_slot == "a" else b"_b\x00\x00"
    ctrl[4:8] = pack("<I", BOOTCTRL_MAGIC)
    if ctrl[8] == 0:
        ctrl[8] = 1
    if (ctrl[9] & 0x07) < 2:
        ctrl[9] = (ctrl[9] & 0xF8) | 2

    ctrl[0x0C + target_idx * 2] = 0x7F
    ctrl[0x0C + target_idx * 2 + 1] &= 0xFE

    other_b0 = ctrl[0x0C + other_idx * 2]
    if (other_b0 & 0x0F) >= 0x0F:
        ctrl[0x0C + other_idx * 2] = (other_b0 & 0xF0) | 0x0E

    ctrl[0x1C:0x20] = pack("<I", zlib.crc32(ctrl[:0x1C]) & 0xFFFFFFFF)
    chunk[0:BOOTCTRL_SIZE] = ctrl
    return bytes(chunk)


class _ProgressProxy:
    def __init__(self, engine: "GoldEngine"):
        self.engine = engine
        self._last_emit = 0.0

    def emit(self, pos: int, total: Optional[int] = None):
        if total is None or total <= 0:
            total = self.engine._active_task_total_bytes
        now = time.monotonic()
        if pos > 0 and (total <= 0 or pos < total) and (now - self._last_emit) < 0.08:
            return
        self._last_emit = now

        if total > 0:
            pct = min(100, max(0, int((pos / total) * 100)))
            curr_mb = pos / (1024 * 1024)
            tot_mb = total / (1024 * 1024)
            if tot_mb >= 1.0:
                prog_str = f"{pct}% ({curr_mb:.1f} MB / {tot_mb:.1f} MB)"
            else:
                prog_str = f"{pct}% ({pos // 1024} KB / {total // 1024} KB)"
        else:
            prog_str = f"{pos // 1024} KB"

        part_name = self.engine._current_partition_name
        part_idx = self.engine._current_partition_index
        part_tot = self.engine._total_partitions

        if part_name:
            if part_tot > 1:
                status_msg = f"Flashing [{part_name}] ({part_idx}/{part_tot}) • {prog_str}"
            else:
                status_msg = f"Transferring [{part_name}] • {prog_str}"
        else:
            status_msg = f"Transferring • {prog_str}"

        if self.engine.progress_callback:
            self.engine.progress_callback(pos, total if total > 0 else 100, status_msg)


class MtkLogHandler(logging.Handler):
    _INFO_KEYWORDS = (
        "status", "error", "write", "flash", "protect", "seccfg",
        "denied", "lock", "fail", "success", "jumping", "received",
        "stage", "vcom", "usbdk", "winusb", "libusb0", "usb link",
        "serial port", "appleusbcdc", "handshake", "device detected",
    )

    def __init__(self, engine: "GoldEngine"):
        super().__init__()
        self.engine = engine
        self._last_msg = ""
        self._last_time = 0.0

    def emit(self, record):
        try:
            msg = record.getMessage().strip()
            if not msg:
                return

            now = time.time()
            if msg == self._last_msg and (now - self._last_time) < 0.2:
                return
            self._last_msg = msg
            self._last_time = now

            lvl = record.levelname.lower()
            msg_low = msg.lower()
            if lvl in ("critical", "error"):
                self.engine.log("error", f"[DA] {msg}")
            elif lvl == "warning":
                self.engine.log("warning", f"[DA] {msg}")
            elif (
                lvl == "info"
                and "waiting for preloader" not in msg_low
                and any(k in msg_low for k in self._INFO_KEYWORDS)
            ):
                self.engine.log("info", f"[DA] {msg}")

            if not self.engine.is_connected and self.engine.progress_callback:
                if "uploading xflash stage 1" in msg_low or "uploading stage 1" in msg_low:
                    self.engine.progress_callback(55, 100, "Uploading Stage 1 Download-Agent (0x200000)...")
                elif "successfully uploaded stage 1" in msg_low:
                    self.engine.progress_callback(65, 100, "Stage 1 uploaded, syncing...")
                elif "da sync" in msg_low:
                    self.engine.progress_callback(68, 100, "DA Sync acknowledged by hardware...")
                elif "uploading stage 2" in msg_low:
                    self.engine.progress_callback(72, 100, "Uploading Stage 2 Download-Agent (0x40000000)...")
                elif "successfully uploaded stage 2" in msg_low:
                    self.engine.progress_callback(80, 100, "Stage 2 uploaded • SLA policy accepted")
        except Exception:
            pass


class GoldEngine:
    def __init__(self):
        self.device_info = DeviceInfo()
        self.is_connected = False
        self._cancel_requested = False

        self.mtk = None
        self.da_handler = None
        self.custom_da_path: Optional[str] = None
        self.custom_preloader_path: Optional[str] = None
        self.connection_mode = DEFAULT_CONNECTION_MODE
        self.log_callback: Optional[Callable[[str, str], None]] = None
        self.progress_callback: Optional[Callable[[int, int, str], None]] = None
        self._active_task_total_bytes = 0
        self._current_partition_name = ""
        self._current_partition_index = 0
        self._total_partitions = 0
        self._last_soc_id = ""
        self._last_security_config: Optional[Tuple[bool, bool, bool]] = None

    @staticmethod
    def _get_app_data_dir() -> str:
        candidates = [
            os.path.join(os.path.expanduser("~"), ".gold_flash_tool"),
            os.path.join(tempfile.gettempdir(), "gold_flash_tool"),
        ]
        for path in candidates:
            try:
                os.makedirs(path, exist_ok=True)
                probe = os.path.join(path, ".write_test")
                with open(probe, "w", encoding="utf-8") as f:
                    f.write("1")
                os.remove(probe)
                return path
            except OSError:
                continue
        return tempfile.gettempdir()

    def _device_cache_path(self) -> str:
        return os.path.join(self._get_app_data_dir(), "device_cache.json")

    def _save_device_meta(
        self,
        random_id_hex: str,
        soc_id: str,
        sbc: bool,
        sla: bool,
        daa: bool,
    ):
        if soc_id:
            self._last_soc_id = soc_id
        self._last_security_config = (sbc, sla, daa)
        if not soc_id:
            return
        try:
            cache_path = self._device_cache_path()
            data = {}
            if os.path.exists(cache_path):
                with open(cache_path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                    if isinstance(loaded, dict):
                        data = loaded
            entry = {
                "soc_id": soc_id,
                "sbc": bool(sbc),
                "sla": bool(sla),
                "daa": bool(daa),
            }
            if random_id_hex:
                data[random_id_hex] = entry
            data["last"] = entry
            with open(cache_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
        except Exception:
            pass

    def _load_device_meta(self, random_id_hex: str = "") -> Dict[str, object]:
        try:
            cache_path = self._device_cache_path()
            if os.path.exists(cache_path):
                with open(cache_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    if random_id_hex and isinstance(data.get(random_id_hex), dict):
                        return data[random_id_hex]
                    if isinstance(data.get("last"), dict) and not random_id_hex:
                        return data["last"]
        except Exception:
            pass

        for hw_dir in (self._get_app_data_dir(), os.getcwd(), os.path.expanduser("~")):
            hw_file = os.path.join(hw_dir, "hwparam.json")
            try:
                if os.path.exists(hw_file):
                    with open(hw_file, "r", encoding="utf-8") as f:
                        hw = json.load(f)
                    raw_soc = str(hw.get("socid") or "").strip().upper()
                    if len(raw_soc) >= 32:
                        return {"soc_id": raw_soc}
            except Exception:
                continue

        if self._last_soc_id:
            return {"soc_id": self._last_soc_id}
        return {}

    def set_custom_da(self, path: Optional[str]):
        cleaned = (path or "").strip()
        self.custom_da_path = cleaned or None

    def set_custom_preloader(self, path: Optional[str]):
        cleaned = (path or "").strip()
        self.custom_preloader_path = cleaned or None

    def set_connection_mode(self, mode: str):
        self.connection_mode = mode if mode in CONNECTION_MODES else DEFAULT_CONNECTION_MODE

    def _open_problem_advice(self, problem: str) -> str:
        if self.connection_mode == "usbdk":
            return (
                f"UsbDk cannot open the phone ({problem}). Close other flash tools, "
                "or disconnect and switch Connection to COM port."
            )
        return (
            f"Windows sees the phone but it cannot be opened ({problem}). Close other flash tools "
            "and extra copies of this app, then plug the phone in again."
        )

    def get_effective_da_path(self) -> str:
        return self.custom_da_path or resolve_gold_da()

    def get_effective_preloader_path(self) -> str:
        return self.custom_preloader_path or resolve_gold_preloader()

    def log(self, level: str, message: str):
        if self.log_callback:
            self.log_callback(level, message)
        else:
            print(f"[{level.upper()}] {message}")

    def _attach_log_handlers(self):
        self._detach_log_handlers()
        handler = MtkLogHandler(self)
        mtk_logger = logging.getLogger("mtkclient")
        mtk_logger.propagate = False
        mtk_logger.addHandler(handler)
        logging.getLogger().addHandler(handler)

    def _detach_log_handlers(self):
        for logger in (logging.getLogger("mtkclient"), logging.getLogger()):
            for h in list(logger.handlers):
                if isinstance(h, MtkLogHandler):
                    logger.removeHandler(h)

    def _close_port(self):
        try:
            port = getattr(self.mtk, "port", None)
            if not port:
                return
            cdc = getattr(port, "cdc", None)
            if cdc is not None:
                try:
                    cdc.close()
                except Exception:
                    pass
            ser = getattr(port, "serial", None)
            if ser is not None:
                for op in (ser.reset_input_buffer, ser.reset_output_buffer, ser.close):
                    try:
                        op()
                    except Exception:
                        pass
        except Exception:
            pass

    def is_link_present(self) -> bool:
        """Non-intrusive OS/USB presence check for the active device link."""
        if not self.is_connected or not self.mtk or not getattr(self.mtk, "port", None):
            return False
        return bool(self.mtk.port.is_link_present())

    def handle_connection_lost(self):
        """Cleanly tear down a dropped USB link without marking user cancellation."""
        self._close_port()
        self.is_connected = False
        self.device_info.connected = False
        self.log("warning", "Lost connection to device !")

    def cancel(self):
        self._cancel_requested = True
        self.log("warning", "Operation cancellation requested...")
        self._close_port()

    def _drain_open_port(self):
        try:
            cdc = getattr(self.mtk.port, "cdc", None)
            if cdc is None:
                return
            drain = getattr(cdc, "drain", None)
            if callable(drain):
                drain(limit=0.15)
        except Exception:
            pass

    def _probe_da_link(self, timeout_ms: int = 250) -> bool:
        """Probe whether an active Stage 2 XFlash DA is already running without mutating config."""
        try:
            from mtkclient.Library.DA.xflash.xflash_lib import DAXFlash
            self._drain_open_port()
            probe = DAXFlash(self.mtk, self.mtk.daloader.daconfig, self.mtk._DAloader__logger.level if hasattr(self.mtk, "_DAloader__logger") else logging.INFO)
            return bool(probe.probe_active_da(timeout_ms=timeout_ms))
        except Exception as e:
            self.log("debug", f"Active DA probe did not match: {e}")
            return False

    def _attach_active_da(self, da_path: str, skip_probe: bool = False) -> bool:
        """Attempt to attach directly to an already-running Stage 2 XFlash DA."""
        try:
            if not skip_probe and not self._probe_da_link(timeout_ms=400):
                return False

            self.mtk.config.init_hwcode(SUPPORTED_HW_CODE)
            self.mtk.config.hw_sub_code = SUPPORTED_HW_SUB_CODE
            self.mtk.config.hwver = 0xCA00
            self.mtk.config.swver = 0x0
            self.mtk.daloader.daconfig.loader = da_path
            self.mtk.daloader.daconfig.reconnect = False
            self.mtk.daloader.daconfig.setup()
            self.mtk.daloader.patch = False
            self.mtk.daloader.set_da()

            daxflash = getattr(self.mtk.daloader.da, "daxflash", self.mtk.daloader.da)
            if not daxflash:
                return False

            self.log("info", "Active Download-Agent (DA2) detected — resuming session...")
            if not daxflash.reinit(display=False):
                return False
            try:
                daxflash.set_checksum_level(0x0)
            except Exception:
                pass
            try:
                if daxflash.get_sla_status():
                    daxflash.handle_sla(daxflash.daconfig.da2 or b"")
            except Exception:
                pass

            self.mtk.reinited = True
            return True
        except Exception as e:
            self.log("debug", f"Active DA attach failed: {e}")
            return False

    def _populate_storage_info(self):
        storage_info = StorageInfo()
        try:
            daxflash = getattr(self.mtk.daloader.da, "daxflash", self.mtk.daloader.da)
            ufs_obj = getattr(daxflash, "ufs", getattr(self.mtk.daloader.daconfig.storage, "ufs", None))
            if ufs_obj and getattr(ufs_obj, "type", 0) != 0:
                storage_info.storage_type = "UFS 2.2"
                storage_info.block_size = getattr(ufs_obj, "block_size", 4096)
                if getattr(ufs_obj, "cid", None):
                    cid_bytes = ufs_obj.cid
                    storage_info.vendor_id = hex(cid_bytes[0])
                    try:
                        storage_info.ufs_id = (
                            cid_bytes[2:].decode("ascii", errors="ignore").strip().replace("\x00", "")
                        )
                    except Exception:
                        storage_info.ufs_id = cid_bytes.hex()
                    storage_info.vendor_name = f"{storage_info.vendor_id} ({storage_info.ufs_id or 'Micron / UFS'})"
                if getattr(ufs_obj, "fwver", None):
                    fw_raw = ufs_obj.fwver
                    try:
                        fw_txt = fw_raw.decode("ascii", errors="ignore").strip().replace("\x00", "")
                        storage_info.fw_ver = fw_txt if fw_txt.isprintable() and fw_txt else fw_raw.hex()
                    except Exception:
                        storage_info.fw_ver = fw_raw.hex() if isinstance(fw_raw, (bytes, bytearray)) else str(fw_raw)
                if getattr(ufs_obj, "lu0_size", 0) > 0:
                    cap_gb = ufs_obj.lu0_size / (1024 ** 3)
                    storage_info.userarea_size = f"{cap_gb:.2f} GB"
            self.device_info.storage = storage_info
            self.log(
                "success",
                f"Storage detected: {storage_info.storage_type} "
                f"(Capacity: {storage_info.userarea_size}, Blocksize: {hex(storage_info.block_size)})",
            )
        except Exception as e:
            self.log("warning", f"Could not query storage parameters: {e}")

    def connect(self, is_reconnect: bool = False) -> bool:
        self._cancel_requested = False

        if self.custom_da_path and not os.path.exists(self.custom_da_path):
            self.log("error", f"Custom DA file not found: {self.custom_da_path}")
            return False
        if self.custom_preloader_path and not os.path.exists(self.custom_preloader_path):
            self.log("error", f"Custom Preloader file not found: {self.custom_preloader_path}")
            return False

        da_path = self.get_effective_da_path()
        pl_path = self.get_effective_preloader_path()
        da_label = f"{os.path.basename(da_path)} (Custom)" if self.custom_da_path else os.path.basename(da_path)
        pl_label = f"{os.path.basename(pl_path)} (Custom)" if self.custom_preloader_path else os.path.basename(pl_path)

        if is_reconnect:
            self.log("info", "Waiting for device to reconnect in PreLoader / DA mode...")
            if self.progress_callback:
                self.progress_callback(0, 100, "Waiting for device to reconnect...")
        else:
            self.log("info", "Starting device connection...")
            self.log("info", "Target: Xiaomi Redmi Note 13 5G / 13R Pro / Poco X6 Neo (gold / iron)")
            self.log("info", f"DA file: {da_label}")
            self.log("info", f"Preloader file: {pl_label}")
            if sys.platform.startswith("win32"):
                self.log("info", f"Connection: {CONNECTION_MODES[self.connection_mode]}")
            self.log("info", "Waiting for MediaTek PreLoader / BROM USB port...")
            self.log(
                "info",
                "HINT: Power off phone completely, then plug USB cable in without pressing buttons "
                "(or reconnect if already in PreLoader / DA mode).",
            )
            if self.progress_callback:
                self.progress_callback(0, 100, "Waiting for MediaTek PreLoader / BROM USB... Plug USB now")

        try:
            from mtkclient.config.mtk_config import MtkConfig
            from mtkclient.Library.DA.mtk_da_handler import DaHandler
            from mtkclient.Library.mtk_class import Mtk
            from mtkclient.Library.Partitions.gpt import GptSettings

            config = MtkConfig(loglevel=logging.INFO, gui=None, guiprogress=None)
            config.hwparam_path = self._get_app_data_dir()
            config.gpt_settings = GptSettings(0, 0, 0)
            config.guiprogress = _ProgressProxy(self)
            config.loader = da_path
            config.preloader_filename = pl_path
            if sys.platform.startswith("win32"):
                config.logchannel = "USB"
            if pl_path and os.path.exists(pl_path):
                with open(pl_path, "rb") as f:
                    config.preloader = f.read()

            self.mtk = Mtk(config=config, loglevel=logging.INFO)
            self.mtk.port.set_connection_mode(self.connection_mode)
            self.da_handler = DaHandler(self.mtk, logging.INFO)
            self._attach_log_handlers()

            connected_device = False
            attached_live_da = False
            prefer_serial = False
            problem_since = None
            problem_reported = False

            while not self._cancel_requested:
                try:
                    if self.mtk.port.wait_for_device(max_attempts=1, wait=False, prefer_serial=prefer_serial):
                        if getattr(self.mtk.port.cdc, "connected", False):
                            if self.progress_callback:
                                self.progress_callback(10, 100, "USB port detected! Initializing link...")
                            if is_reconnect:
                                self.log("info", "Device reconnected in preloader mode...")
                            else:
                                self.log("info", "MediaTek USB port detected! Running handshake...")

                            pid = getattr(self.mtk.port.cdc, "pid", None)
                            if pid == DA_HIGHSPEED_PID:
                                if self.progress_callback:
                                    self.progress_callback(50, 100, "Active DA port detected! Resuming session...")
                                if self._attach_active_da(da_path):
                                    connected_device = True
                                    attached_live_da = True
                                    break
                            elif pid not in self.mtk.port.BROM_PIDS and self._probe_da_link(timeout_ms=250):
                                if self.progress_callback:
                                    self.progress_callback(50, 100, "Active DA session detected! Resuming...")
                                if self._attach_active_da(da_path, skip_probe=True):
                                    connected_device = True
                                    attached_live_da = True
                                    break

                            self._drain_open_port()
                            if self.progress_callback:
                                self.progress_callback(20, 100, "MediaTek USB port detected! Running handshake...")

                            if self.mtk.preloader.init(maxtries=1):
                                hwcode = getattr(self.mtk.config, "hwcode", 0)
                                hw_sub = getattr(self.mtk.config, "hw_sub_code", 0)
                                is_iot = getattr(self.mtk.config, "iot", False)
                                if is_iot or hwcode != SUPPORTED_HW_CODE or (hw_sub and hw_sub != SUPPORTED_HW_SUB_CODE):
                                    self.log(
                                        "error",
                                        f"Unsupported device rejected! Detected HW code {hex(hwcode)} "
                                        f"(sub {hex(hw_sub)}). This tool ONLY supports Xiaomi gold/iron "
                                        f"(Dimensity 6080 / MT6833 0x989).",
                                    )
                                    if self.progress_callback:
                                        self.progress_callback(0, 100, "Unsupported device rejected (gold/iron only)")
                                    self._close_port()
                                    self.is_connected = False
                                    self.device_info.connected = False
                                    return False
                                if not getattr(self.mtk.config, "socid", None):
                                    try:
                                        self._drain_open_port()
                                        retry_soc = self.mtk.preloader.get_socid()
                                        if retry_soc and len(retry_soc) >= 16:
                                            self.mtk.config.set_socid(retry_soc)
                                    except Exception:
                                        pass
                                connected_device = True
                                if self.progress_callback:
                                    self.progress_callback(30, 100, "Handshake accepted! Reading SoC info...")
                                break

                            self.log("warning", "Handshake timed out; waiting for USB port...")
                            if sys.platform.startswith("win32") or sys.platform.startswith("darwin"):
                                prefer_serial = not prefer_serial
                            self._close_port()
                    else:
                        prefer_serial = False
                except Exception as e:
                    self.log("debug", f"Connect probe retry: {e}")

                # The first attempts often fail while Windows is still setting
                # the port up, so only mention a problem that persists.
                problem = self.mtk.port.open_problem()
                if not problem:
                    problem_since = None
                elif problem_since is None:
                    problem_since = time.monotonic()
                elif not problem_reported and time.monotonic() - problem_since >= OPEN_PROBLEM_NOTICE_DELAY:
                    problem_reported = True
                    self.log("warning", self._open_problem_advice(problem))

                if not self._cancel_requested:
                    time.sleep(0.03)

            if not connected_device or self._cancel_requested:
                if not is_reconnect:
                    self.log("warning", "Device connection cancelled or aborted.")
                self._close_port()
                return False

            is_brom = bool(getattr(self.mtk.config, "is_brom", False))
            self.device_info.connection_mode = "PreLoader USB / BROM"
            if not attached_live_da:
                if is_brom:
                    self.log("success", "MediaTek BROM USB Port Detected!")
                else:
                    self.log("success", "MediaTek PreLoader USB VCOM Port Detected!")

            link = (
                getattr(self.mtk.port.cdc, "portname", None)
                if self.mtk.port.cdc.is_serial
                else getattr(self.mtk.port.cdc, "active_backend_name", None)
            )
            if link:
                self.device_info.connection_mode += f" ({link})"

            port_name = getattr(self.mtk.port.cdc, "port", "MediaTek USB VCOM")
            self.device_info.connected = True
            self.device_info.port = str(port_name)
            self.device_info.cpu = "Dimensity 6080"
            self.device_info.hw_code = hex(getattr(self.mtk.config, "hwcode", 0x989))
            self.device_info.hw_sub_code = hex(getattr(self.mtk.config, "hw_sub_code", 0x8A00))
            self.device_info.hw_ver = hex(getattr(self.mtk.config, "hwver", 0xCA00))
            self.device_info.sw_ver = hex(getattr(self.mtk.config, "swver", 0x0))

            if not attached_live_da:
                socid = getattr(self.mtk.config, "socid", b"")
                if socid and isinstance(socid, (bytes, bytearray)):
                    self.device_info.soc_id = socid.hex().upper()
                    self.log("success", f"SOC_ID detected: {self.device_info.soc_id}")
                elif isinstance(socid, str) and socid and socid != "-":
                    self.device_info.soc_id = socid
                    self.log("success", f"SOC_ID detected: {self.device_info.soc_id}")
                else:
                    self.device_info.soc_id = ""

                tc = getattr(self.mtk.config, "target_config", {})
                if tc:
                    self.device_info.sbc_enabled = bool(tc.get("sbc", True))
                    self.device_info.sla_enabled = bool(tc.get("sla", True))
                    self.device_info.daa_enabled = bool(tc.get("daa", True))
                    self.log(
                        "info",
                        f"Hardware Security: SBC={self.device_info.sbc_enabled}, "
                        f"SLA={self.device_info.sla_enabled}, DAA={self.device_info.daa_enabled}",
                    )

                if self.progress_callback:
                    self.progress_callback(
                        40, 100,
                        f"Hardware Security verified: SBC={self.device_info.sbc_enabled}, SLA={self.device_info.sla_enabled}",
                    )
                    self.progress_callback(50, 100, "Uploading Stage 1 Download-Agent (0x200000)...")

                self.log("info", "Uploading Stage 1 Download-Agent (0x200000)...")
                self.mtk = self.da_handler.configure_da(self.mtk)
                if self.mtk is None or self.mtk.daloader is None:
                    self.log("error", "Failed to configure DA stage!")
                    return False

                if self.progress_callback:
                    self.progress_callback(85, 100, "DA Stage 1 & Stage 2 uploaded successfully!")
                self.log("success", "DA Stage 1 & Stage 2 uploaded successfully!")
                self.log("success", "SLA Security Policy bypass accepted by hardware.")

                dax = getattr(self.mtk.daloader.da, "daxflash", self.mtk.daloader.da)
                rid = getattr(dax, "randomid", None) if dax else None
                rid_hex = rid.hex() if isinstance(rid, (bytes, bytearray)) and rid else ""
                self._save_device_meta(
                    rid_hex,
                    self.device_info.soc_id,
                    self.device_info.sbc_enabled,
                    self.device_info.sla_enabled,
                    self.device_info.daa_enabled,
                )
            else:
                dax = getattr(self.mtk.daloader.da, "daxflash", self.mtk.daloader.da)
                rid = getattr(dax, "randomid", None) if dax else None
                rid_hex = rid.hex() if isinstance(rid, (bytes, bytearray)) and rid else ""
                cached = self._load_device_meta(rid_hex)
                if not cached and self._last_soc_id:
                    cached = {"soc_id": self._last_soc_id}
                cached_soc = str(cached.get("soc_id") or "").strip().upper()
                if cached_soc:
                    self.device_info.soc_id = cached_soc
                    self.log("success", f"SOC_ID detected: {self.device_info.soc_id}")
                if self._last_security_config is not None:
                    (
                        self.device_info.sbc_enabled,
                        self.device_info.sla_enabled,
                        self.device_info.daa_enabled,
                    ) = self._last_security_config
                elif cached and all(k in cached for k in ("sbc", "sla", "daa")):
                    self.device_info.sbc_enabled = bool(cached["sbc"])
                    self.device_info.sla_enabled = bool(cached["sla"])
                    self.device_info.daa_enabled = bool(cached["daa"])
                if self.progress_callback:
                    self.progress_callback(85, 100, "Resumed active Stage 2 Download-Agent session!")
                self.log("success", "Resumed active DA Stage 2 session!")

            self.log("info", "Reading device storage configuration...")
            if self.progress_callback:
                self.progress_callback(90, 100, "Reading device storage configuration (UFS 2.2)...")
            self._populate_storage_info()

            if self.progress_callback:
                self.progress_callback(95, 100, "Reading GPT & Dynamic Partition Tables from UFS storage...")
            self.log("info", "Reading GPT & Dynamic Partition Tables from UFS storage...")
            partitions = self.refresh_partitions()
            if not partitions:
                self.log("warning", "GPT table empty or unreadable.")
            else:
                self.log("success", f"Successfully loaded {len(partitions)} partitions!")

            active_slot = self.device_info.active_slot or "a"
            self.log("info", f"Active boot slot: [{active_slot}]")

            if self.progress_callback:
                self.progress_callback(
                    100, 100,
                    "Device Reconnected" if is_reconnect else "Device Connected",
                )

            self.is_connected = True
            return True

        except Exception as e:
            self.log("error", f"Connection failed with error: {str(e)}")
            self.log("debug", traceback.format_exc())
            self.is_connected = False
            return False

    # -----------------------------------------------------------------------
    # Partition discovery (GPT + Android dynamic partitions inside `super`)
    # -----------------------------------------------------------------------

    def _read_all_super_lp_metadata(
        self, super_part: PartitionInfo
    ) -> Tuple[Dict[int, LpMetadata], bool]:
        """Read and verify all valid LpMetadata slots from ``super``.

        Returns ``(slot_metas, slots_identical)`` where ``slot_metas`` maps
        slot index (0, 1, ...) to its parsed ``LpMetadata``, and
        ``slots_identical`` is True when multiple slots are present and all
        have byte-identical raw blobs (e.g. fresh stock flash).
        """
        if not self.mtk or not self.mtk.daloader:
            return {}, False
        try:
            geom_len = LP_PARTITION_RESERVED_BYTES + LP_METADATA_GEOMETRY_SIZE * 2
            head = self.mtk.daloader.readflash(
                addr=super_part.offset_bytes,
                length=geom_len,
                filename="",
                parttype="user",
                display=False,
            )
            if not head or len(head) < geom_len:
                return {}, False

            geometry = parse_geometry(bytes(head))
            if geometry is None:
                return {}, False

            loaded_blobs: Dict[int, bytes] = {}
            slot_metas: Dict[int, LpMetadata] = {}
            slot_count = max(1, min(geometry.metadata_slot_count, 4))

            for slot in range(slot_count):
                for offset in (geometry.primary_slot_offset(slot), geometry.backup_slot_offset(slot)):
                    raw = self.mtk.daloader.readflash(
                        addr=super_part.offset_bytes + offset,
                        length=geometry.metadata_max_size,
                        filename="",
                        parttype="user",
                        display=False,
                    )
                    if not raw or len(raw) < geometry.metadata_max_size:
                        continue
                    blob = bytes(raw)
                    meta = parse_metadata_blob(blob, geometry, slot_index=slot)
                    if meta is not None:
                        loaded_blobs[slot] = blob
                        slot_metas[slot] = meta
                        break

            blob_values = list(loaded_blobs.values())
            slots_identical = len(blob_values) > 1 and all(b == blob_values[0] for b in blob_values[1:])
            return slot_metas, slots_identical
        except Exception as e:
            self.log("debug", f"Could not parse super dynamic partition metadata: {e}")
            return {}, False

    def _write_super_lp_metadata(
        self,
        super_part: PartitionInfo,
        meta: LpMetadata,
        slots_to_update: List[int],
    ) -> bool:
        """Write serialized LpMetadata to both primary and backup copies of each slot and verify."""
        blob = serialize_metadata(meta)
        geom = meta.geometry
        for slot in slots_to_update:
            for label, rel_off in (
                (f"primary slot {slot}", geom.primary_slot_offset(slot)),
                (f"backup slot {slot}", geom.backup_slot_offset(slot)),
            ):
                abs_off = super_part.offset_bytes + rel_off
                ok = self.mtk.daloader.writeflash(
                    addr=abs_off,
                    length=len(blob),
                    filename="",
                    offset=0,
                    parttype="user",
                    wdata=blob,
                    display=False,
                    partname="",
                )
                if not ok:
                    self.log("error", f"Failed writing super metadata ({label}) at 0x{abs_off:x}")
                    return False
                verify_raw = self.mtk.daloader.readflash(
                    addr=abs_off,
                    length=len(blob),
                    filename="",
                    parttype="user",
                    display=False,
                )
                if not verify_raw or bytes(verify_raw[: len(blob)]) != blob:
                    self.log("error", f"Readback verification failed for super metadata ({label})")
                    return False
        return True

    def refresh_partitions(self) -> List[PartitionInfo]:
        if not self.mtk or not self.mtk.daloader:
            return []

        try:
            if not getattr(self.mtk.config, "gpt_settings", None):
                from mtkclient.Library.Partitions.gpt import GptSettings
                self.mtk.config.gpt_settings = GptSettings(0, 0, 0)

            _data, guid_gpt = self.mtk.daloader.get_gpt()
            if not guid_gpt:
                return []

            entries = getattr(guid_gpt, "partentries", guid_gpt if isinstance(guid_gpt, list) else [])
            pagesize = getattr(guid_gpt, "sectorsize", getattr(self.mtk.config, "pagesize", 512)) or 512

            part_list: List[PartitionInfo] = []
            for idx, part in enumerate(entries):
                name = getattr(part, "name", f"part_{idx}")
                start_lba = getattr(part, "sector", 0)
                if not start_lba and hasattr(part, "first_lba") and part.first_lba != 0:
                    start_lba = part.first_lba

                num_sectors = getattr(part, "sectors", 0)
                if not num_sectors and hasattr(part, "last_lba") and part.last_lba >= start_lba:
                    num_sectors = part.last_lba - start_lba + 1

                offset_bytes = start_lba * pagesize
                size_bytes = num_sectors * pagesize

                unique = getattr(part, "unique", b"")
                unique_str = unique.hex() if isinstance(unique, bytes) else str(unique)

                type_guid = getattr(part, "type", b"")
                type_str = type_guid.hex() if isinstance(type_guid, bytes) else str(type_guid)

                part_list.append(
                    PartitionInfo(
                        index=idx + 1,
                        name=name,
                        start_sector=start_lba,
                        num_sectors=num_sectors,
                        offset_bytes=offset_bytes,
                        size_bytes=size_bytes,
                        unique_guid=unique_str,
                        type_guid=type_str,
                        is_active_slot=name.endswith("_a"),
                    )
                )

            if not any(p.name.lower() == "frp" for p in part_list):
                frp_offset = 0x2B08000
                frp_size = 0x100000
                frp_part = PartitionInfo(
                    index=0,
                    name="frp",
                    start_sector=frp_offset // pagesize,
                    num_sectors=frp_size // pagesize,
                    offset_bytes=frp_offset,
                    size_bytes=frp_size,
                    unique_guid="5f6a2c79-6617-4b85-02ac-c2975a14d2d7",
                    type_guid="EFI_BASIC_DATA",
                    is_active_slot=False,
                )
                insert_idx = next(
                    (i for i, p in enumerate(part_list) if p.offset_bytes > frp_offset),
                    len(part_list),
                )
                part_list.insert(insert_idx, frp_part)

            boot1_size = 4 * 1024 * 1024
            boot2_size = 4 * 1024 * 1024
            try:
                st = getattr(self.mtk.daloader.daconfig, "storage", None)
                if st and hasattr(st, "ufs"):
                    if getattr(st.ufs, "lu1_size", 0) > 0:
                        boot1_size = st.ufs.lu1_size
                    if getattr(st.ufs, "lu2_size", 0) > 0:
                        boot2_size = st.ufs.lu2_size
                elif st and hasattr(st, "emmc"):
                    if getattr(st.emmc, "boot1_size", 0) > 0:
                        boot1_size = st.emmc.boot1_size
                    if getattr(st.emmc, "boot2_size", 0) > 0:
                        boot2_size = st.emmc.boot2_size
            except Exception:
                pass

            preloader_b = PartitionInfo(
                index=2,
                name="preloader_b",
                start_sector=0,
                num_sectors=boot2_size // pagesize,
                offset_bytes=0,
                size_bytes=boot2_size,
                unique_guid="UFS_BOOT2_LUN2",
                type_guid="BOOTLOADER_ROM",
                is_active_slot=False,
            )
            preloader_a = PartitionInfo(
                index=1,
                name="preloader_a",
                start_sector=0,
                num_sectors=boot1_size // pagesize,
                offset_bytes=0,
                size_bytes=boot1_size,
                unique_guid="UFS_BOOT1_LUN1",
                type_guid="BOOTLOADER_ROM",
                is_active_slot=True,
            )
            part_list.insert(0, preloader_b)
            part_list.insert(0, preloader_a)

            # Set GPT list temporarily so detect_active_slot() can locate misc/para
            self.device_info.partitions = part_list
            active_slot = self.detect_active_slot()
            self.device_info.active_slot = active_slot

            # Parse Android dynamic logical partitions across ALL `super` metadata slots
            # so both _a and _b partitions (system, product, vendor, vendor_dlkm, etc.)
            # are visible even after Virtual A/B OTA updates strip inactive entries.
            super_part = next((p for p in part_list if p.name.lower() == "super"), None)
            if super_part is not None:
                slot_metas, _ = self._read_all_super_lp_metadata(super_part)
                if slot_metas:
                    existing_names = {p.name.lower() for p in part_list}
                    super_idx = part_list.index(super_part)
                    active_slot_idx = 1 if active_slot == "b" else 0

                    # Map partition name (lower) -> (slot_idx, lp_meta, lp_part)
                    chosen_logical: Dict[str, Tuple[int, LpMetadata, object]] = {}
                    for slot_idx in sorted(slot_metas.keys()):
                        meta = slot_metas[slot_idx]
                        for lp_part in meta.partitions:
                            lname = lp_part.name.lower()
                            if lname in existing_names or lname.endswith("-cow") or lname.endswith("_cow"):
                                continue
                            cur = chosen_logical.get(lname)
                            if cur is None:
                                chosen_logical[lname] = (slot_idx, meta, lp_part)
                                continue
                            cur_slot, cur_meta, cur_part = cur
                            cur_size = cur_meta.get_partition_size(cur_part)
                            new_size = meta.get_partition_size(lp_part)
                            preferred_owner = 0 if lname.endswith("_a") else (1 if lname.endswith("_b") else active_slot_idx)
                            if (new_size > 0 and cur_size == 0) or (
                                slot_idx == preferred_owner and (new_size > 0 or cur_size == 0)
                            ):
                                chosen_logical[lname] = (slot_idx, meta, lp_part)

                    logical_entries: List[PartitionInfo] = []
                    logical_by_name: Dict[str, PartitionInfo] = {}
                    for lname, (slot_idx, meta, lp_part) in chosen_logical.items():
                        exts = meta.get_partition_extents(lp_part)
                        ext_tuples = [(e.target_type, e.offset_bytes, e.size_bytes) for e in exts]
                        total_size = sum(e.size_bytes for e in exts)
                        first_linear = next(
                            (e.offset_bytes for e in exts if e.target_type == LP_TARGET_TYPE_LINEAR),
                            0,
                        )
                        abs_offset = super_part.offset_bytes + first_linear if total_size > 0 else super_part.offset_bytes
                        group_name = meta.get_group_name(lp_part)
                        entry = PartitionInfo(
                            index=0,
                            name=lp_part.name,
                            start_sector=abs_offset // pagesize,
                            num_sectors=total_size // pagesize,
                            offset_bytes=abs_offset,
                            size_bytes=total_size,
                            unique_guid=f"SUPER ({group_name})",
                            type_guid="ANDROID_DYNAMIC",
                            is_active_slot=lname.endswith(f"_{active_slot}"),
                            is_logical=True,
                            logical_group=group_name,
                            logical_extents=ext_tuples,
                            super_offset_bytes=super_part.offset_bytes,
                            lp_slot_index=slot_idx,
                        )
                        logical_by_name[lname] = entry

                    # Synthesize any missing _a / _b Virtual A/B counterpart so both slots are flashable
                    for lname, entry in list(logical_by_name.items()):
                        if lname.endswith("_a"):
                            peer_name = entry.name[:-2] + "_b"
                            peer_slot_idx = 1 if 1 in slot_metas else next(iter(slot_metas.keys()))
                            peer_group = (
                                entry.logical_group[:-2] + "_b"
                                if entry.logical_group.endswith("_a")
                                else entry.logical_group
                            )
                        elif lname.endswith("_b"):
                            peer_name = entry.name[:-2] + "_a"
                            peer_slot_idx = 0 if 0 in slot_metas else next(iter(slot_metas.keys()))
                            peer_group = (
                                entry.logical_group[:-2] + "_a"
                                if entry.logical_group.endswith("_b")
                                else entry.logical_group
                            )
                        else:
                            continue

                        peer_low = peer_name.lower()
                        if peer_low in existing_names or peer_low in logical_by_name:
                            continue
                        logical_by_name[peer_low] = PartitionInfo(
                            index=0,
                            name=peer_name,
                            start_sector=super_part.offset_bytes // pagesize,
                            num_sectors=0,
                            offset_bytes=super_part.offset_bytes,
                            size_bytes=0,
                            unique_guid=f"SUPER ({peer_group})",
                            type_guid="ANDROID_DYNAMIC",
                            is_active_slot=peer_low.endswith(f"_{active_slot}"),
                            is_logical=True,
                            logical_group=peer_group,
                            logical_extents=[],
                            super_offset_bytes=super_part.offset_bytes,
                            lp_slot_index=peer_slot_idx,
                        )

                    def _logical_sort_key(item: PartitionInfo):
                        n = item.name.lower()
                        if n.endswith("_a"):
                            return (n[:-2], 0)
                        if n.endswith("_b"):
                            return (n[:-2], 1)
                        return (n, 2)

                    logical_entries = sorted(logical_by_name.values(), key=_logical_sort_key)
                    # Insert right after `super` so logical partitions stay grouped cleanly
                    for offset_i, lp_entry in enumerate(logical_entries, start=1):
                        part_list.insert(super_idx + offset_i, lp_entry)

            for i, p in enumerate(part_list):
                p.index = i + 1

            self.device_info.partitions = part_list
            self._sync_partition_active_slots(active_slot)
            return part_list
        except Exception as e:
            self.log("error", f"Failed to read GPT: {e}")
            self.log("debug", traceback.format_exc())
            return []

    def _find_bootctrl_partition(self) -> Optional[PartitionInfo]:
        parts = self.device_info.partitions or []
        for name in ("misc", "para"):
            match = next((p for p in parts if p.name.lower() == name), None)
            if match is not None:
                return match
        return None

    def _sync_partition_active_slots(self, active_slot: str):
        suffix = f"_{(active_slot or 'a').strip().lstrip('_').lower()}"
        for p in self.device_info.partitions or []:
            p.is_active_slot = p.name.lower().endswith(suffix)

    def detect_active_slot(self) -> str:
        if not self.mtk or not self.mtk.daloader:
            return "a"
        try:
            target = self._find_bootctrl_partition()
            if target:
                data = self.mtk.daloader.readflash(
                    addr=target.offset_bytes,
                    length=4096,
                    filename="",
                    parttype="user",
                    display=False,
                )
                slot = parse_active_slot_from_misc(data)
                if slot:
                    return slot
        except Exception as e:
            self.log("debug", f"Could not detect active slot from partition: {e}")
        return "a"

    def change_active_slot(self, target_slot: Optional[str] = None) -> Optional[str]:
        if not (self.is_connected and self.mtk and self.mtk.daloader):
            self.log("error", "Device is not connected in PreLoader/DA mode.")
            return None

        self._cancel_requested = False
        daxflash = getattr(self.mtk.daloader.da, "daxflash", self.mtk.daloader.da)
        if not daxflash or not hasattr(daxflash, "set_rsc_info"):
            self.log("error", "DA handler does not support SET_RSC_INFO (0x2000d).")
            return None

        target = self._find_bootctrl_partition()
        if not target:
            self.log("error", "Neither 'misc' nor 'para' partition found in GPT table.")
            return None
        if target.size_bytes < 4096:
            self.log("error", f"Partition [{target.name}] is too small ({target.size_bytes} bytes).")
            return None

        try:
            if self.progress_callback:
                self.progress_callback(15, 100, f"Reading boot control metadata from [{target.name}]...")
            self.log("info", f"Reading boot control metadata from [{target.name}]...")

            orig_raw = self.mtk.daloader.readflash(
                addr=target.offset_bytes,
                length=4096,
                filename="",
                parttype="user",
                display=False,
            )
            if not orig_raw or len(orig_raw) < 4096:
                got_len = len(orig_raw) if orig_raw else 0
                self.log("error", f"Failed to read 4096 bytes from [{target.name}] (got {got_len}).")
                return None
            orig_data = bytes(orig_raw)

            current_slot = parse_active_slot_from_misc(orig_data) or self.device_info.active_slot or "a"
            if target_slot is None or not str(target_slot).strip():
                new_slot = "b" if current_slot == "a" else "a"
            else:
                norm = str(target_slot).strip().lstrip("_").lower()
                if norm not in ("a", "b"):
                    self.log("error", f"Invalid target boot slot: {target_slot!r}")
                    return None
                new_slot = norm

            if not any(
                p.name.lower() in (f"boot_{new_slot}", f"lk_{new_slot}")
                for p in (self.device_info.partitions or [])
            ):
                self.log("error", f"Target slot partitions (boot_{new_slot}/lk_{new_slot}) not found in GPT table.")
                return None

            new_chunk = build_switched_bootctrl_chunk(orig_data, new_slot)

            if self.progress_callback:
                self.progress_callback(50, 100, f"Updating active boot slot (_{current_slot} -> _{new_slot})...")
            self.log(
                "info",
                f"Writing updated boot_control (_{current_slot} -> _{new_slot}) to "
                f"[{target.name}+0x{BOOTCTRL_OFFSET:x}] via DA SET_RSC_INFO...",
            )

            if not daxflash.set_rsc_info(target.name, BOOTCTRL_OFFSET, new_chunk):
                self.log("error", f"DA SET_RSC_INFO failed while updating [{target.name}].")
                return None

            if self.progress_callback:
                self.progress_callback(80, 100, f"Verifying boot control metadata in [{target.name}]...")
            verify_raw = self.mtk.daloader.readflash(
                addr=target.offset_bytes,
                length=4096,
                filename="",
                parttype="user",
                display=False,
            )
            if not verify_raw or len(verify_raw) < 4096:
                self.log("error", f"Readback verification failed: could not read 4096 bytes from [{target.name}].")
                return None
            verify_data = bytes(verify_raw)

            if verify_data[BOOTCTRL_OFFSET : BOOTCTRL_OFFSET + RSC_WRITE_SIZE] != new_chunk:
                self.log("error", "Readback verification failed: boot control chunk mismatch after SET_RSC_INFO.")
                return None
            if (
                verify_data[:BOOTCTRL_OFFSET] != orig_data[:BOOTCTRL_OFFSET]
                or verify_data[BOOTCTRL_OFFSET + RSC_WRITE_SIZE : 4096]
                != orig_data[BOOTCTRL_OFFSET + RSC_WRITE_SIZE : 4096]
            ):
                self.log("error", f"Readback verification failed: surrounding data in [{target.name}] was altered.")
                return None
            if parse_active_slot_from_misc(verify_data) != new_slot:
                self.log("error", f"Readback verification failed: parsed slot did not match _{new_slot}.")
                return None

            self.device_info.active_slot = new_slot
            self.refresh_partitions()
            self.log(
                "success",
                f"Active boot slot changed from [_{current_slot}] to [_{new_slot}] and verified! "
                f"PreLoader will automatically sync the UFS boot partition on the next reboot.",
            )
            if self.progress_callback:
                self.progress_callback(100, 100, f"Active boot slot changed to _{new_slot}")
            return new_slot
        except Exception as e:
            self.log("error", f"Failed to change boot slot: {e}")
            return None

    # -----------------------------------------------------------------------
    # Partition Read / Write / Erase (physical GPT + dynamic `super` logical)
    # -----------------------------------------------------------------------

    def _find_partition(self, part_name: str, allow_slot_fallback: bool = False) -> Optional[PartitionInfo]:
        low = part_name.lower()
        part = next((p for p in self.device_info.partitions if p.name.lower() == low), None)
        if part is not None or not allow_slot_fallback:
            return part
        active = (self.device_info.active_slot or "a").lower()
        for suffix in (f"_{active}", "_a", "_b"):
            part = next((p for p in self.device_info.partitions if p.name.lower() == f"{low}{suffix}"), None)
            if part is not None:
                return part
        return None

    def _read_logical_partition(self, part: PartitionInfo, out_filepath: str) -> bool:
        if part.size_bytes <= 0 or not part.logical_extents:
            self.log("error", f"Logical partition [{part.name}] is currently empty (0 B) in super.")
            return False

        # Fast path: single linear extent -> direct DA streaming read
        if len(part.logical_extents) == 1 and part.logical_extents[0][0] == LP_TARGET_TYPE_LINEAR:
            _ttype, ext_off, ext_len = part.logical_extents[0]
            return bool(
                self.mtk.daloader.readflash(
                    addr=part.super_offset_bytes + ext_off,
                    length=ext_len,
                    filename=out_filepath,
                    parttype="user",
                    display=True,
                )
            )

        # Multi-extent or ZERO-extent logical partition
        chunk_max = 8 * 1024 * 1024
        bytes_done = 0
        with open(out_filepath, "wb") as out_f:
            for ttype, ext_off, ext_len in part.logical_extents:
                if self._cancel_requested:
                    return False
                remaining = ext_len
                cur_off = ext_off
                while remaining > 0:
                    if self._cancel_requested:
                        return False
                    step = min(remaining, chunk_max)
                    if ttype == LP_TARGET_TYPE_ZERO:
                        out_f.write(b"\x00" * step)
                    else:
                        buf = self.mtk.daloader.readflash(
                            addr=part.super_offset_bytes + cur_off,
                            length=step,
                            filename="",
                            parttype="user",
                            display=False,
                        )
                        if not buf or len(buf) < step:
                            return False
                        out_f.write(buf)
                    bytes_done += step
                    cur_off += step
                    remaining -= step
                    if self.progress_callback:
                        self.progress_callback(
                            bytes_done,
                            part.size_bytes,
                            f"Transferring [{part.name}] • {int(bytes_done * 100 / part.size_bytes)}%",
                        )
        return True

    def read_partition(self, part_name: str, out_filepath: str) -> bool:
        if not self.is_connected or not self.mtk or not self.mtk.daloader:
            self.log("error", "Device is not connected.")
            return False

        self._cancel_requested = False
        target_part = self._find_partition(part_name)
        if not target_part:
            self.log("error", f"Partition '{part_name}' not found in partition table!")
            return False

        self._active_task_total_bytes = target_part.size_bytes
        self._current_partition_name = target_part.name
        self._current_partition_index = 1
        self._total_partitions = 1

        self.log("info", f"Reading partition [{target_part.name}] ({target_part.human_size}) to: {out_filepath}")
        try:
            if target_part.is_logical:
                res = self._read_logical_partition(target_part, out_filepath)
            else:
                target_low = target_part.name.lower()
                if target_low in ("preloader", "preloader_a", "boot1", "lu1"):
                    parttype, addr = "boot1", 0
                elif target_low in ("preloader_b", "boot2", "lu2"):
                    parttype, addr = "boot2", 0
                else:
                    parttype, addr = "user", target_part.offset_bytes

                res = self.mtk.daloader.readflash(
                    addr=addr,
                    length=target_part.size_bytes,
                    filename=out_filepath,
                    parttype=parttype,
                    display=True,
                )

            if res:
                self.log("success", f"Successfully read [{target_part.name}] to {out_filepath}")
                return True
            self.log("error", f"Failed reading partition [{target_part.name}]")
            return False
        except Exception as e:
            self.log("error", f"Exception reading [{target_part.name}]: {e}")
            return False

    def _write_extent_range(
        self,
        super_offset: int,
        extents: List[Tuple[int, int, int]],
        logical_offset: int,
        data: bytes,
    ) -> bool:
        """Write ``data`` at ``logical_offset`` across a logical partition's linear extents."""
        pos = 0
        rem = len(data)
        cur_logical = 0
        for ttype, ext_off, ext_len in extents:
            if rem <= 0:
                break
            ext_end = cur_logical + ext_len
            if logical_offset + pos < ext_end and logical_offset + pos + rem > cur_logical:
                if ttype != LP_TARGET_TYPE_LINEAR:
                    raise IOError("Cannot write into a ZERO logical extent")
                delta = (logical_offset + pos) - cur_logical
                take = min(rem, ext_len - delta)
                abs_addr = super_offset + ext_off + delta
                chunk = data[pos : pos + take]
                ok = self.mtk.daloader.writeflash(
                    addr=abs_addr,
                    length=len(chunk),
                    filename="",
                    offset=0,
                    parttype="user",
                    wdata=chunk,
                    display=False,
                    partname="",
                )
                if not ok:
                    return False
                pos += take
                rem -= take
            cur_logical = ext_end
        return rem == 0

    def _write_logical_partition(self, target_part: PartitionInfo, in_filepath: str) -> bool:
        super_part = self._find_partition("super")
        if super_part is None:
            self.log("error", "Physical 'super' partition not found in GPT table!")
            return False

        active_slot = self.device_info.active_slot or "a"
        slot_metas, slots_identical = self._read_all_super_lp_metadata(super_part)
        if not slot_metas:
            self.log("error", "Could not read Android dynamic partition metadata from 'super'.")
            return False

        pname_low = target_part.name.lower()
        target_slot_idx = target_part.lp_slot_index
        if target_slot_idx not in slot_metas:
            if pname_low.endswith("_a") and 0 in slot_metas:
                target_slot_idx = 0
            elif pname_low.endswith("_b") and 1 in slot_metas:
                target_slot_idx = 1
            else:
                pref = 1 if active_slot == "b" and 1 in slot_metas else 0
                target_slot_idx = pref if pref in slot_metas else next(iter(slot_metas.keys()))

        lp_meta = slot_metas[target_slot_idx]

        # Protect live extents owned by other metadata slots from being overwritten on resize
        extra_used_ranges: List[Tuple[int, int]] = []
        if not slots_identical:
            for s_idx, other_meta in slot_metas.items():
                if s_idx == target_slot_idx:
                    continue
                for p in other_meta.partitions:
                    if p.name.lower() == pname_low:
                        continue
                    for e in other_meta.get_partition_extents(p):
                        if e.target_type == LP_TARGET_TYPE_LINEAR and e.num_sectors > 0:
                            extra_used_ranges.append((e.target_data, e.target_data + e.num_sectors))

        sparse_info = parse_sparse_header(in_filepath)
        required_size = sparse_info.unpacked_size if sparse_info else os.path.getsize(in_filepath)
        if required_size <= 0:
            self.log("error", f"Image file is empty: {in_filepath}")
            return False

        lp_part, meta_changed = resize_logical_partition(
            lp_meta,
            target_part.name,
            required_size,
            extra_used_ranges=extra_used_ranges,
            group_name=target_part.logical_group,
        )
        new_extents = [
            (e.target_type, e.offset_bytes, e.size_bytes)
            for e in lp_meta.get_partition_extents(lp_part)
        ]

        if meta_changed:
            self.log(
                "info",
                f"Resized logical partition [{target_part.name}] in super metadata "
                f"({target_part.size_bytes} -> {lp_meta.get_partition_size(lp_part)} bytes).",
            )

        self._active_task_total_bytes = required_size
        self._current_partition_name = target_part.name

        if sparse_info is not None:
            self.log(
                "info",
                f"Flashing Android sparse image [{os.path.basename(in_filepath)}] "
                f"(unpacked {required_size} bytes) to logical partition [{target_part.name}]...",
            )
            written_logical = 0
            for log_off, chunk in iter_sparse_writes(in_filepath, sparse_info, max_segment_bytes=8 * 1024 * 1024):
                if self._cancel_requested:
                    return False
                if not self._write_extent_range(super_part.offset_bytes, new_extents, log_off, chunk):
                    return False
                written_logical = max(written_logical, log_off + len(chunk))
                if self.progress_callback:
                    pct = min(100, int(written_logical * 100 / required_size))
                    self.progress_callback(
                        written_logical,
                        required_size,
                        f"Flashing [{target_part.name}] • {pct}%",
                    )
        else:
            self.log(
                "info",
                f"Flashing raw image [{os.path.basename(in_filepath)}] ({required_size} bytes) "
                f"to logical partition [{target_part.name}]...",
            )
            if len(new_extents) == 1 and new_extents[0][0] == LP_TARGET_TYPE_LINEAR:
                _ttype, ext_off, _ext_len = new_extents[0]
                ok = self.mtk.daloader.writeflash(
                    addr=super_part.offset_bytes + ext_off,
                    length=required_size,
                    filename=in_filepath,
                    offset=0,
                    parttype="user",
                    display=True,
                    partname="",
                )
                if not ok:
                    return False
            else:
                chunk_max = 8 * 1024 * 1024
                pos = 0
                with open(in_filepath, "rb") as f:
                    while pos < required_size:
                        if self._cancel_requested:
                            return False
                        buf = f.read(min(chunk_max, required_size - pos))
                        if not buf:
                            break
                        if not self._write_extent_range(super_part.offset_bytes, new_extents, pos, buf):
                            return False
                        pos += len(buf)
                        if self.progress_callback:
                            pct = min(100, int(pos * 100 / required_size))
                            self.progress_callback(pos, required_size, f"Flashing [{target_part.name}] • {pct}%")

        if meta_changed:
            slots_to_update = sorted(slot_metas.keys()) if slots_identical else [lp_meta.slot_index]
            self.log("info", f"Updating super LpMetadata slot(s) {slots_to_update}...")
            if not self._write_super_lp_metadata(super_part, lp_meta, slots_to_update):
                return False
            self.refresh_partitions()

        return True

    def write_partition(self, part_name: str, in_filepath: str, batch_mode: bool = False) -> bool:
        if not self.is_connected or not self.mtk or not self.mtk.daloader:
            self.log("error", "Device is not connected.")
            return False

        self._cancel_requested = False
        if not os.path.exists(in_filepath):
            self.log("error", f"File not found: {in_filepath}")
            return False

        target_part = self._find_partition(part_name, allow_slot_fallback=True)
        if not target_part:
            self.log("error", f"Partition '{part_name}' not found in partition table!")
            return False

        if not batch_mode:
            self._current_partition_index = 1
            self._total_partitions = 1
        self._current_partition_name = target_part.name

        if target_part.is_logical:
            try:
                ok = self._write_logical_partition(target_part, in_filepath)
                if ok:
                    self.log("success", f"Successfully flashed logical partition [{target_part.name}]!")
                    return True
                self.log("error", f"Failed to flash logical partition [{target_part.name}]")
                return False
            except Exception as e:
                self.log("error", f"Exception writing logical partition [{target_part.name}]: {e}")
                return False

        target_low = target_part.name.lower()
        flash_filepath = in_filepath
        is_temp_logo = False
        try:
            if target_low in ("logo", "logo_a", "logo_b"):
                flash_filepath, is_temp_logo = prepare_logo_image(in_filepath)
                if is_temp_logo:
                    self.log("info", f"Prepared signed logo image for [{target_part.name}] (stock cert wrapper applied).")

            file_size = os.path.getsize(flash_filepath)
            if file_size > target_part.size_bytes:
                self.log(
                    "error",
                    f"File size ({file_size} bytes) exceeds partition capacity ({target_part.size_bytes} bytes)!",
                )
                return False

            self._active_task_total_bytes = file_size

            self.log("info", f"Writing [{os.path.basename(in_filepath)}] ({file_size} bytes) to partition [{target_part.name}]...")
            if target_low in ("preloader", "preloader_a", "boot1", "lu1"):
                parttype, addr, partname = "boot1", 0, "preloader"
            elif target_low in ("preloader_b", "boot2", "lu2"):
                parttype, addr, partname = "boot2", 0, "preloader_backup"
            else:
                parttype, addr, partname = "user", target_part.offset_bytes, target_part.name

            res = self.mtk.daloader.writeflash(
                addr=addr,
                length=file_size,
                filename=flash_filepath,
                offset=0,
                parttype=parttype,
                display=True,
                partname=partname,
            )
            if res:
                self.log("success", f"Successfully flashed [{target_part.name}]!")
                if target_low == "super":
                    self.log("info", "Refreshing dynamic partition table from updated super image...")
                    self.refresh_partitions()
                return True
            self.log("error", f"Failed to flash [{target_part.name}]")
            return False
        except Exception as e:
            self.log("error", f"Exception writing [{target_part.name}]: {e}")
            return False
        finally:
            if is_temp_logo and flash_filepath != in_filepath and os.path.exists(flash_filepath):
                try:
                    os.remove(flash_filepath)
                except OSError:
                    pass

    def erase_partition(self, part_name: str, batch_mode: bool = False) -> bool:
        if not self.is_connected or not self.mtk or not self.mtk.daloader:
            self.log("error", "Device is not connected.")
            return False

        target_part = self._find_partition(part_name)
        if not target_part:
            self.log("error", f"Partition '{part_name}' not found!")
            return False

        self._active_task_total_bytes = target_part.size_bytes
        self._current_partition_name = target_part.name
        if not batch_mode:
            self._current_partition_index = 1
            self._total_partitions = 1

        if target_part.is_logical:
            if target_part.size_bytes <= 0 or not target_part.logical_extents:
                self.log("info", f"Logical partition [{target_part.name}] is already empty (0 B).")
                return True
            self.log("warning", f"Formatting logical partition [{target_part.name}] inside super...")
            try:
                for ttype, ext_off, ext_len in target_part.logical_extents:
                    if self._cancel_requested:
                        return False
                    if ttype != LP_TARGET_TYPE_LINEAR or ext_len <= 0:
                        continue
                    ok = self.mtk.daloader.formatflash(
                        addr=target_part.super_offset_bytes + ext_off,
                        length=ext_len,
                        partitionname="",
                        parttype="user",
                        display=True,
                    )
                    if not ok:
                        self.log("error", f"Failed to erase logical partition [{target_part.name}]")
                        return False
                self.log("success", f"Logical partition [{target_part.name}] erased successfully!")
                return True
            except Exception as e:
                self.log("error", f"Exception erasing logical partition [{target_part.name}]: {e}")
                return False

        self.log("warning", f"Formatting partition [{target_part.name}]...")
        try:
            target_low = target_part.name.lower()
            if target_low in ("preloader", "preloader_a", "boot1", "lu1"):
                parttype, addr = "boot1", 0
            elif target_low in ("preloader_b", "boot2", "lu2"):
                parttype, addr = "boot2", 0
            else:
                parttype, addr = "user", target_part.offset_bytes

            res = self.mtk.daloader.formatflash(
                addr=addr,
                length=target_part.size_bytes,
                partitionname=target_part.name,
                parttype=parttype,
                display=True,
            )
            if res:
                self.log("success", f"Partition [{target_part.name}] erased successfully!")
                if target_low == "super":
                    self.log("info", "Refreshing partition table after super erase...")
                    self.refresh_partitions()
                return True
            self.log("error", f"Failed to erase [{target_part.name}]")
            return False
        except Exception as e:
            self.log("error", f"Exception erasing [{target_part.name}]: {e}")
            return False

    def flash_scatter_partitions(self, partitions: List[Dict[str, str]]) -> bool:
        if not self.is_connected or not self.mtk or not self.mtk.daloader:
            self.log("error", "Device is not connected.")
            return False

        self._cancel_requested = False
        success = True
        total = len(partitions)
        self._total_partitions = total

        self.log("info", f"Starting Firmware Download ({total} partitions)...")
        for idx, item in enumerate(partitions):
            if self._cancel_requested:
                self.log("warning", "Firmware flashing aborted by user.")
                return False

            part_name = item.get("part_name", "")
            file_path = item.get("file_path", "")

            if not file_path or not os.path.exists(file_path):
                self.log("warning", f"Skipping [{part_name}]: file not found ({file_path})")
                continue

            self._current_partition_index = idx + 1
            self._current_partition_name = part_name
            self.log("info", f"[{idx + 1}/{total}] Flashing [{part_name}] <= {os.path.basename(file_path)}")
            if not self.write_partition(part_name, file_path, batch_mode=True):
                self.log("error", f"Failed flashing partition [{part_name}]!")
                success = False
                break

        if success and not self._cancel_requested:
            self.log("success", f"Firmware Flash Completed Successfully ({total} partitions written)!")
            return True
        return False

    def format_userdata_metadata_cache(self) -> bool:
        if not self.is_connected or not self.mtk or not self.mtk.daloader:
            self.log("error", "Device is not connected.")
            return False

        self.log("warning", "Starting Factory Reset: Formatting userdata, metadata & cache...")
        success_count = 0

        for pname in ("userdata", "metadata", "cache"):
            part = self._find_partition(pname)
            if not part:
                self.log("info", f"Partition [{pname}] not found in GPT table (skipping).")
                continue

            self.log("info", f"Formatting [{part.name}] ({part.human_size})...")
            if self.erase_partition(part.name):
                self.log("success", f"Successfully formatted [{part.name}]!")
                success_count += 1
            else:
                self.log("error", f"Failed formatting [{part.name}]")

        if success_count > 0:
            self.log("success", f"Factory Reset Completed: {success_count} partition(s) successfully formatted!")
            return True
        self.log("error", "Failed to format any wipe partitions.")
        return False

    def erase_frp(self) -> bool:
        if not self.is_connected or not self.mtk or not self.mtk.daloader:
            self.log("error", "Device is not connected.")
            return False

        part = self._find_partition("frp")
        if not part:
            self.log("error", "FRP partition ('frp') not found in partition table.")
            return False

        self.log("warning", f"Removing FRP Lock: erasing [{part.name}] ({part.human_size})...")
        if self.erase_partition(part.name):
            self.log("success", "FRP lock removed successfully (frp partition erased).")
            return True
        self.log("error", "Failed to erase FRP partition.")
        return False

    def _flash_preloader_both_slots(self) -> bool:
        pl_path = self.get_effective_preloader_path()
        if not pl_path or not os.path.exists(pl_path):
            self.log("error", f"Preloader binary not found: {pl_path}")
            return False

        part_names = {p.name.lower() for p in self.device_info.partitions}
        slots = [s for s in ("preloader_a", "preloader_b") if s in part_names]
        if not slots:
            slots = ["preloader"] if "preloader" in part_names else ["preloader_a", "preloader_b"]

        for slot in slots:
            if not self.write_partition(slot, pl_path):
                self.log("error", f"Failed to flash Preloader to [{slot}]!")
                return False
        self.log("success", f"Preloader flashed successfully to {', '.join(slots)}.")
        return True

    def _flash_lk_both_slots(self, lk_filepath: str, label: str = "LK") -> bool:
        if not lk_filepath or not os.path.exists(lk_filepath):
            self.log("error", f"{label} image not found: {lk_filepath}")
            return False

        part_names = {p.name.lower() for p in self.device_info.partitions}
        slots = [s for s in ("lk_a", "lk_b") if s in part_names]
        if not slots and "lk" in part_names:
            slots = ["lk"]
        if not slots:
            self.log("error", "No LK partitions (lk_a/lk_b/lk) found in GPT table!")
            return False

        for slot in slots:
            if not self.write_partition(slot, lk_filepath):
                self.log("error", f"Failed to flash {label} to [{slot}]!")
                return False
        return True

    def _wipe_userdata_and_metadata(self) -> bool:
        part_names = {p.name.lower(): p.name for p in self.device_info.partitions}
        targets = [part_names[n] for n in ("userdata", "metadata") if n in part_names]
        if not targets:
            self.log("error", "Neither userdata nor metadata partition found in GPT table!")
            return False

        for pname in targets:
            if not self.erase_partition(pname):
                self.log("error", f"Failed to wipe partition [{pname}]!")
                return False
        return True

    def unlock_bootloader(self) -> bool:
        self.log("info", "Starting Instant Bootloader Unlock ...")
        if not (self.is_connected and self.mtk and self.mtk.daloader):
            self.log("error", "Device must be connected in Preloader/DA mode first to flash Preloader, LK, and wipe data.")
            return False

        self._cancel_requested = False
        gold_lk = resolve_gold_lk()
        if not gold_lk or not os.path.exists(gold_lk):
            self.log("error", f"Bundled lk.img not found: {gold_lk}")
            return False

        if not self._flash_preloader_both_slots():
            return False
        if not self._flash_lk_both_slots(gold_lk, label="Unlocked LK (lk.img)"):
            return False
        if not self._wipe_userdata_and_metadata():
            return False

        self.log("success", "Instant Bootloader Unlock completed !")
        return True

    def lock_bootloader(self) -> bool:
        self.log("info", "Starting Spoof Lock State ...")
        if not (self.is_connected and self.mtk and self.mtk.daloader):
            self.log("error", "Device must be connected in Preloader/DA mode first to flash Preloader, gold-kaeru.bin, and wipe data.")
            return False

        self._cancel_requested = False
        gold_kaeru = resolve_gold_kaeru()
        if not gold_kaeru or not os.path.exists(gold_kaeru):
            self.log("error", f"Bundled gold-kaeru.bin not found: {gold_kaeru}")
            return False

        if not self._flash_preloader_both_slots():
            return False
        if not self._flash_lk_both_slots(gold_kaeru, label="Kaeru LK (gold-kaeru.bin)"):
            return False
        if not self._wipe_userdata_and_metadata():
            return False

        self.log("success", "Spoof Lock State completed !")
        return True

    def reboot_device(self, mode: str = "system") -> bool:
        mode = (mode or "system").strip().lower()
        if mode not in ("fastboot", "system"):
            self.log("error", f"Unsupported reboot mode: {mode}")
            return False

        if not (self.is_connected and self.mtk and self.mtk.daloader and self.da_handler):
            self.log("error", "Device is not connected.")
            return False

        self._cancel_requested = False

        from mtkclient.Library.DA.mtk_daloader import DAloader
        from mtkclient.Library.meta import META

        label = "Fastboot" if mode == "fastboot" else "System"
        self.log("info", f"Preparing to reboot device to {label}...")
        if self.progress_callback:
            self.progress_callback(25, 100, f"Preparing reboot to {label}...")

        try:
            if mode == "system":
                if self.progress_callback:
                    self.progress_callback(70, 100, "Sending DA reboot command (System)...")
                ok = self.da_handler.reboot(self.mtk, bootmode=DAloader.ShutDownModes.HOME_SCREEN)
            else:
                if self.progress_callback:
                    self.progress_callback(45, 100, "Sending DA fastboot reboot command...")
                ok = self.da_handler.reboot(self.mtk, bootmode=DAloader.ShutDownModes.FASTBOOT)
                if ok and not self._cancel_requested:
                    if self.progress_callback:
                        self.progress_callback(60, 100, "Rebooting to Fastboot (waiting for PreLoader handshake)...")
                    for _ in range(8):
                        if self._cancel_requested:
                            break
                        time.sleep(0.05)
                    if not self._cancel_requested:
                        meta = META(self.mtk, logging.INFO)
                        if meta.init(
                            META.Mode.FASTBOOT.value,
                            timeout_s=8.0,
                            cancel_check=lambda: self._cancel_requested,
                        ):
                            self.log("success", "PreLoader accepted FASTBOOT handshake (TOOBTSAF) — booting into Fastboot mode!")
                        elif not self._cancel_requested:
                            self.log(
                                "info",
                                "DA fastboot reboot command sent. If the phone did not enter Fastboot automatically, hold Volume Down while it boots.",
                            )

            if ok:
                self.log("success", f"Reboot command ({label}) sent successfully!")
                if self.progress_callback:
                    self.progress_callback(100, 100, f"Reboot command sent ({label})")
            else:
                self.log("error", f"Failed to send DA reboot command ({label}).")
            return bool(ok)
        except Exception as e:
            self.log("error", f"Exception during reboot ({label}): {e}")
            return False
        finally:
            self.disconnect(mark_cancelled=False)

    def disconnect(self, mark_cancelled: bool = True):
        if mark_cancelled:
            self._cancel_requested = True
        self._close_port()
        self._detach_log_handlers()
        self.is_connected = False
        self.device_info.connected = False
        self.log("info", "Disconnected from device.")
