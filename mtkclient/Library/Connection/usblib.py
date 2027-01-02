import logging
import os
import sys
from queue import Queue
import usb.core
import usb.util
import time
import inspect
import traceback
import array
import usb.backend.libusb0
import usb.backend.libusb1
from struct import pack, calcsize
from enum import Enum
from binascii import hexlify
from ctypes import c_void_p, c_int

from mtkclient.Library.utils import write_object
from mtkclient.Library.Connection.devicehandler import DeviceClass

USB_DIR_OUT = 0
USB_DIR_IN = 0x80

USB_TYPE_MASK = (0x03 << 5)
USB_TYPE_STANDARD = (0x00 << 5)
USB_TYPE_CLASS = (0x01 << 5)
USB_TYPE_VENDOR = (0x02 << 5)
USB_TYPE_RESERVED = (0x03 << 5)

USB_RECIP_MASK = 0x1f
USB_RECIP_DEVICE = 0x00
USB_RECIP_INTERFACE = 0x01
USB_RECIP_ENDPOINT = 0x02
USB_RECIP_OTHER = 0x03
USB_RECIP_PORT = 0x04
USB_RECIP_RPIPE = 0x05

tag = 0


class CdcCmds:
    SEND_ENCAPSULATED_COMMAND = 0x00
    GET_ENCAPSULATED_RESPONSE = 0x01
    SET_COMM_FEATURE = 0x02
    GET_COMM_FEATURE = 0x03
    CLEAR_COMM_FEATURE = 0x04
    SET_AUX_LINE_STATE = 0x10
    SET_HOOK_STATE = 0x11
    PULSE_SETUP = 0x12
    SEND_PULSE = 0x13
    SEND_PULSE_TIME = 0x14
    RING_AUX_JACK = 0x15
    SET_LINE_CODING = 0x20
    GET_LINE_CODING = 0x21
    SET_CONTROL_LINE_STATE = 0x22
    SEND_BREAK = 0x23
    SET_RINGER_PARMS = 0x30
    GET_RINGER_PARMS = 0x31
    SET_OPERATION_PARMS = 0x32
    GET_OPERATION_PARMS = 0x33
    SET_LINE_PARMS = 0x34
    GET_LINE_PARMS = 0x35
    DIAL_DIGITS = 0x36
    SET_UNIT_PARAMETER = 0x37
    GET_UNIT_PARAMETER = 0x38
    CLEAR_UNIT_PARAMETER = 0x39
    GET_PROFILE = 0x3A
    SET_ETHERNET_MULTICAST_FILTERS = 0x40
    SET_ETHERNET_POWER_MANAGEMENT_PATTERN_FILTER = 0x41
    GET_ETHERNET_POWER_MANAGEMENT_PATTERN_FILTER = 0x42
    SET_ETHERNET_PACKET_FILTER = 0x43
    GET_ETHERNET_STATISTIC = 0x44
    SET_ATM_DATA_FORMAT = 0x50
    GET_ATM_DEVICE_STATISTICS = 0x51
    SET_ATM_DEFAULT_VC = 0x52
    GET_ATM_VC_STATISTICS = 0x53
    GET_NTB_PARAMETERS = 0x80
    GET_NET_ADDRESS = 0x81
    SET_NET_ADDRESS = 0x82
    GET_NTB_FORMAT = 0x83
    SET_NTB_FORMAT = 0x84
    GET_NTB_INPUT_SIZE = 0x85
    SET_NTB_INPUT_SIZE = 0x86
    GET_MAX_DATAGRAM_SIZE = 0x87
    SET_MAX_DATAGRAM_SIZE = 0x88
    GET_CRC_MODE = 0x89
    SET_CRC_MODE = 0x8A


class UsbClass(DeviceClass):

    @staticmethod
    def load_windows_dll():
        if os.name == 'nt':
            try:
                windows_dir = os.path.join(os.path.abspath(os.path.dirname(__file__)), "..", "..", "Windows")
                try:
                    os.add_dll_directory(windows_dir)
                except Exception:
                    pass
                os.environ['PATH'] = windows_dir + ';' + os.environ['PATH']
            except Exception:
                pass
            del windows_dir

    def __init__(self, loglevel=logging.INFO, portconfig=None, devclass=-1):
        super().__init__(loglevel, portconfig, devclass)
        self.load_windows_dll()
        self.connected = False
        self.timeout = 1000
        self.buffer = array.array('B', [0]) * 1048576
        self.vid = None
        self.pid = None
        self.fast = False
        self.stopbits = None
        self.databits = None
        self.interface = None
        self.parity = None
        self.baudrate = None
        self.EP_IN = None
        self.EP_OUT = None
        self.is_serial = False
        self._libusb_dll = None
        self._usbdk_backend = None
        self._usbdk_checked = False
        self._libusb0_backend = None
        self._libusb0_checked = False
        self._driver_warned = False
        self.last_driver_warning = None
        self.active_backend_name = None
        self.usbdk_only = False
        self.open_blocked = None
        self._last_open_error = None
        self.configuration = None
        self.queue = Queue()
        self.rxleft = bytearray()
        if sys.platform.startswith('freebsd') or sys.platform.startswith('linux') or sys.platform.startswith('darwin'):
            import ctypes.util as _cu
            import os as _os
            _cands = []
            _is_darwin = sys.platform.startswith('darwin')
            _lib_names = ('libusb-1.0.0.dylib', 'libusb-1.0.dylib') if _is_darwin else ('libusb-1.0.so.0', 'libusb-1.0.so')
            if getattr(sys, 'frozen', False):
                _meipass = getattr(sys, '_MEIPASS', _os.path.dirname(_os.path.abspath(sys.executable)))
                _exe_dir = _os.path.dirname(_os.path.abspath(sys.executable))
                _frozen_dirs = [_meipass, _exe_dir, _os.path.join(_exe_dir, '_internal')]
                if _is_darwin:
                    _frozen_dirs.extend([
                        _os.path.normpath(_os.path.join(_exe_dir, '..', 'Frameworks')),
                        _os.path.normpath(_os.path.join(_exe_dir, '..', 'Resources')),
                    ])
                for _d in _frozen_dirs:
                    for _libname in _lib_names:
                        _p = _os.path.join(_d, _libname)
                        if _os.path.exists(_p):
                            _cands.append(_p)
            if _is_darwin:
                for _sys_dir in (
                    '/opt/homebrew/lib',
                    '/opt/homebrew/opt/libusb/lib',
                    '/usr/local/lib',
                    '/usr/local/opt/libusb/lib',
                    '/opt/local/lib',
                ):
                    for _libname in _lib_names:
                        _p = _os.path.join(_sys_dir, _libname)
                        if _os.path.exists(_p):
                            _cands.append(_p)
            _found = _cu.find_library('usb-1.0')
            if _found:
                _cands.append(_found)
            _cands.extend(_lib_names)
            self.backend = None
            for _cand in _cands:
                self.backend = usb.backend.libusb1.get_backend(find_library=lambda x, c=_cand: c)
                if self.backend is not None:
                    break
            if self.backend is None:
                self.backend = usb.backend.libusb1.get_backend()
        elif sys.platform.startswith('win32'):
            import os as _os
            _bundled = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))), 'Windows',
                                     'libusb-1.0.dll' if calcsize("P") * 8 == 64 else 'libusb32-1.0.dll')
            _use = _bundled if _os.path.exists(_bundled) else _os.path.basename(_bundled)
            self._libusb_dll = _use
            self.backend = usb.backend.libusb1.get_backend(find_library=lambda x: _use)
        if self.backend is not None:
            try:
                if hasattr(self.backend.lib, 'libusb_set_option'):
                    self.backend.lib.libusb_set_option.argtypes = [c_void_p, c_int]
            except Exception:
                pass

    def set_fast_mode(self, enabled):
        self.fast = bool(enabled)

    def verify_data(self, data, pre="RX:"):
        if self.__logger.level == logging.DEBUG:
            frame = inspect.currentframe()
            stack_trace = traceback.format_stack(frame)
            td = []
            for trace in stack_trace:
                if "verify_data" not in trace and "Port" not in trace:
                    td.append(trace)
            self.debug(td[:-1])

        if isinstance(data, bytes) or isinstance(data, bytearray):
            if data[:5] == b"<?xml":
                try:
                    rdata = b""
                    for line in data.split(b"\n"):
                        try:
                            self.debug(pre + line.decode('utf-8'))
                            rdata += line + b"\n"
                        except Exception:
                            v = hexlify(line)
                            self.debug(pre + v.decode('utf-8'))
                    return rdata
                except Exception as err:
                    self.debug(str(err))
                    pass
            if logging.DEBUG >= self.__logger.level:
                self.debug(pre + hexlify(data).decode('utf-8'))
        else:
            if logging.DEBUG >= self.__logger.level:
                self.debug(pre + hexlify(data).decode('utf-8'))
        return data

    def get_interface_count(self):
        if self.vid is not None:
            self.device = usb.core.find(idVendor=self.vid, idProduct=self.pid, backend=self.backend)
            if self.device is None:
                self.debug("Couldn't detect the device. Is it connected ?")
                return False
            try:
                if self.device.get_active_configuration() is None:
                    self.device.set_configuration()
            except Exception as err:
                self.debug(str(err))
                try:
                    self.device.set_configuration()
                except Exception as err:
                    self.debug(str(err))
                    pass
            self.configuration = self.device.get_active_configuration()
            self.debug(2, self.configuration)
            return self.configuration.bNumInterfaces
        else:
            self.__logger.error("No device detected. Is it connected ?")
        return 0

    def set_line_coding(self, baudrate=None, parity=0, databits=8, stopbits=1, isFtdi=False):
        sbits = {1: 0, 1.5: 1, 2: 2}
        dbits = {5, 6, 7, 8, 16}
        pmodes = {0, 1, 2, 3, 4}
        brates = {300, 600, 1200, 2400, 4800, 9600, 14400,
                  19200, 28800, 38400, 57600, 115200, 230400, 460800, 921600}

        if stopbits is not None:
            if stopbits not in sbits.keys():
                valid = ", ".join(str(k) for k in sorted(sbits.keys()))
                raise ValueError(f"Valid stopbits are {valid}")
            self.stopbits = stopbits
        else:
            self.stopbits = 0

        if databits is not None:
            if databits not in dbits:
                valid = ", ".join(str(d) for d in sorted(dbits))
                raise ValueError(f"Valid databits are {valid}")
            self.databits = databits
        else:
            self.databits = 0

        if parity is not None:
            if parity not in pmodes:
                valid = ", ".join(str(pm) for pm in sorted(pmodes))
                raise ValueError(f"Valid parity modes are {valid}")
            self.parity = parity
        else:
            self.parity = 0

        if baudrate is not None:
            if baudrate not in brates:
                brs = sorted(brates)
                dif = [abs(br - baudrate) for br in brs]
                best = brs[dif.index(min(dif))]
                raise ValueError(
                    f"Invalid baudrates, nearest valid is {best}")
            self.baudrate = baudrate

        linecode = [
            self.baudrate & 0xff,
            (self.baudrate >> 8) & 0xff,
            (self.baudrate >> 16) & 0xff,
            (self.baudrate >> 24) & 0xff,
            sbits[self.stopbits],
            self.parity,
            self.databits]

        txdir = 0
        req_type = 1
        recipient = 1
        req_type = (txdir << 7) + (req_type << 5) + recipient
        data = bytearray(linecode)
        wIndex = 1 if isFtdi else 0
        try:
            wlen = self.ctrl_transfer(
                req_type, CdcCmds.SET_LINE_CODING,
                data_or_w_length=data, w_index=wIndex)
            self.debug(f"Linecoding set, {wlen}b sent")
        except Exception:
            pass

    def setbreak(self):
        txdir = 0
        req_type = 1
        recipient = 1
        req_type = (txdir << 7) + (req_type << 5) + recipient
        wlen = self.device.ctrl_transfer(
            bm_request_type=req_type, b_request=CdcCmds.SEND_BREAK,
            w_value=0, data_or_w_length=0, w_index=1)
        self.debug(f"Break set, {wlen}b sent")

    def setcontrollinestate(self, rts=None, dtr=None, is_ftdi=False):
        cmds = CdcCmds()
        ctrlstate = (2 if rts else 0) + (1 if dtr else 0)
        if is_ftdi:
            ctrlstate += (1 << 8) if dtr is not None else 0
            ctrlstate += (2 << 8) if rts is not None else 0
        txdir = 0
        req_type = 2 if is_ftdi else 1
        recipient = 0 if is_ftdi else 1
        req_type = (txdir << 7) + (req_type << 5) + recipient

        try:
            wlen = self.ctrl_transfer(
                bm_request_type=req_type,
                b_request=1 if is_ftdi else cmds.SET_CONTROL_LINE_STATE,
                w_value=ctrlstate,
                w_index=1 if is_ftdi else 0,
                data_or_w_length=0)
            self.debug(f"Linecoding set, {wlen}b sent")
        except Exception:
            pass

    def flush(self):
        return

    def _get_usbdk_backend(self):
        if self._usbdk_checked:
            return self._usbdk_backend
        self._usbdk_checked = True
        if not sys.platform.startswith('win32'):
            return None
        lib = getattr(usb.backend.libusb1, '_lib', None)
        if lib is None:
            return None
        try:
            b = usb.backend.libusb1._LibUSB(lib)
            b.lib.libusb_set_option.restype = c_int
            b.lib.libusb_set_option.argtypes = [c_void_p, c_int]
            if b.lib.libusb_set_option(b.ctx, 1) == 0:
                self._usbdk_backend = b
                return self._usbdk_backend
            try:
                b.lib.libusb_exit(b.ctx)
            except Exception:
                pass
        except Exception:
            pass
        return None

    def _get_libusb0_backend(self):
        if self._libusb0_checked:
            return self._libusb0_backend
        self._libusb0_checked = True
        if not sys.platform.startswith('win32'):
            return None
        try:
            self._libusb0_backend = usb.backend.libusb0.get_backend()
        except Exception:
            self._libusb0_backend = None
        return self._libusb0_backend

    def _get_fallback_backend(self):
        usbdk = self._get_usbdk_backend()
        if usbdk is not None:
            return usbdk
        return self._get_libusb0_backend()

    def _find_matching_device(self, devices):
        for dev in devices:
            if dev.idVendor in self.portconfig and dev.idProduct in self.portconfig[dev.idVendor]:
                return dev
        return None

    def _open_with_backend(self, backend, ep_in, ep_out, devclass):
        dev = None
        try:
            for vid in self.portconfig:
                devices = usb.core.find(find_all=True, idVendor=vid, backend=backend) or []
                dev = self._find_matching_device(devices)
                if dev is not None:
                    break
        except Exception:
            return "not_found"
        if dev is None:
            return "not_found"

        self.device = dev
        self.vid = dev.idVendor
        self.pid = dev.idProduct
        self.interface = self.portconfig[dev.idVendor][dev.idProduct]
        self.configuration = None
        self._last_open_error = None

        if not sys.platform.startswith('win32'):
            for iface_idx in (0, 1):
                try:
                    if self.device.is_kernel_driver_active(iface_idx):
                        self.device.detach_kernel_driver(iface_idx)
                except Exception:
                    pass

        try:
            self.configuration = self.device.get_active_configuration()
        except (usb.core.USBError, NotImplementedError, OSError) as err:
            self._last_open_error = str(err)
            try:
                self.device.set_configuration()
                self.configuration = self.device.get_active_configuration()
            except (usb.core.USBError, NotImplementedError, OSError) as err2:
                self._last_open_error = str(err2)
                self.configuration = None

        if self.configuration is None:
            try:
                usb.util.dispose_resources(self.device)
            except Exception:
                pass
            self.device = None
            return "open_failed"

        if self.interface == -1:
            for interfacenum in range(0, self.configuration.bNumInterfaces):
                itf = usb.util.find_descriptor(self.configuration, bInterfaceNumber=interfacenum)
                if itf is None:
                    continue
                if self.devclass != -1:
                    if itf.bInterfaceClass == self.devclass:
                        self.interface = interfacenum
                        break
                else:
                    self.interface = interfacenum
                    break
            if self.interface == -1:
                self.interface = 0
                self.debug("No interface matched devclass, using interface 0.")

        if self.interface >= self.configuration.bNumInterfaces:
            try:
                usb.util.dispose_resources(self.device)
            except Exception:
                pass
            self.device = None
            return "open_failed"

        itf = usb.util.find_descriptor(self.configuration, bInterfaceNumber=self.interface)
        if itf is None:
            try:
                usb.util.dispose_resources(self.device)
            except Exception:
                pass
            self.device = None
            return "open_failed"

        if not sys.platform.startswith('win32'):
            for iface_idx in ({0, self.interface} if self.interface != 0 else {self.interface}):
                try:
                    if self.device.is_kernel_driver_active(iface_idx):
                        self.device.detach_kernel_driver(iface_idx)
                except Exception:
                    pass

        if self.interface != 0:
            try:
                usb.util.claim_interface(self.device, 0)
            except Exception:
                pass

        try:
            usb.util.claim_interface(self.device, self.interface)
        except (usb.core.USBError, NotImplementedError, OSError) as err:
            self._last_open_error = str(err)
            try:
                usb.util.dispose_resources(self.device)
            except Exception:
                pass
            self.device = None
            return "open_failed"

        self.EP_OUT = ep_out
        self.EP_IN = ep_in
        if ep_out == -1:
            self.EP_OUT = usb.util.find_descriptor(
                itf,
                custom_match=lambda xe: usb.util.endpoint_direction(xe.bEndpointAddress) == usb.util.ENDPOINT_OUT
            )
        if ep_in == -1:
            self.EP_IN = usb.util.find_descriptor(
                itf,
                custom_match=lambda xe: usb.util.endpoint_direction(xe.bEndpointAddress) == usb.util.ENDPOINT_IN
            )

        if self.EP_OUT is None or self.EP_IN is None:
            try:
                usb.util.dispose_resources(self.device)
            except Exception:
                pass
            self.device = None
            return "open_failed"

        self.backend = backend
        self.connected = True
        self._driver_warned = False
        if sys.platform.startswith('win32'):
            backend_name = "UsbDk" if backend is self._usbdk_backend else ("libusb0" if backend is self._libusb0_backend else "WinUSB")
            self.active_backend_name = backend_name
            self.info(f"USB link opened via {backend_name} ({self.vid:04x}:{self.pid:04x})")
        return "ok"

    def connect(self, ep_in=-1, ep_out=-1, devclass=0x2):
        if self.connected:
            self.close()
            self.connected = False
        self.device = None
        self.EP_OUT = None
        self.EP_IN = None
        self.configuration = None

        backends = []
        if sys.platform.startswith('win32'):
            usbdk = self._get_usbdk_backend()
            if usbdk is not None:
                backends.append(usbdk)
            if not self.usbdk_only:
                if self.backend is not None and self.backend not in backends:
                    backends.append(self.backend)
                libusb0 = self._get_libusb0_backend()
                if libusb0 is not None and libusb0 not in backends:
                    backends.append(libusb0)
        elif self.backend is not None:
            backends.append(self.backend)

        seen_blocked = False
        self.open_blocked = None
        last_vid_pid = None
        for backend in backends:
            try:
                status = self._open_with_backend(backend, ep_in, ep_out, devclass)
            except Exception:
                status = "open_failed"
            if status == "ok":
                return True
            if status == "open_failed":
                seen_blocked = True
                if self.vid is not None and self.pid is not None:
                    last_vid_pid = (self.vid, self.pid)

        self.last_driver_warning = None
        if seen_blocked:
            self.open_blocked = str(self._last_open_error or "access was refused")
        if seen_blocked and not self._driver_warned:
            self._driver_warned = True
            vp = f" ({last_vid_pid[0]:04x}:{last_vid_pid[1]:04x})" if last_vid_pid else ""
            if sys.platform.startswith('win32'):
                self.last_driver_warning = (
                    f"MediaTek USB device{vp} detected, but Windows blocked raw USB access. "
                    "Run as Administrator with UsbDk installed, or install WinUSB via Zadig."
                )
            elif sys.platform.startswith('darwin'):
                err_msg = str(self._last_open_error or "").strip()
                err_low = err_msg.lower()
                if "access" in err_low or "permission" in err_low or "privilege" in err_low or "errno 13" in err_low:
                    self.last_driver_warning = (
                        f"MediaTek USB device{vp} detected, but macOS denied raw USB access ({err_msg}). "
                        "Run with sudo or grant USB permission."
                    )
                elif "busy" in err_low or "exclusive" in err_low or "errno 16" in err_low:
                    self.last_driver_warning = (
                        f"MediaTek USB device{vp} detected, but macOS AppleUSBCDC / another process locked it ({err_msg}). "
                        "Try serial (/dev/cu.usbmodem*) fallback or run with sudo."
                    )
                else:
                    detail = f" ({err_msg})" if err_msg else ""
                    self.last_driver_warning = (
                        f"MediaTek USB device{vp} detected, but macOS could not open raw USB{detail}. "
                        "Try serial (/dev/cu.usbmodem*) fallback or run with sudo."
                    )
            else:
                err_msg = str(self._last_open_error or "").strip()
                err_low = err_msg.lower()
                if "access" in err_low or "permission" in err_low or "errno 13" in err_low:
                    self.last_driver_warning = (
                        f"MediaTek USB device{vp} detected, but Linux denied USB access ({err_msg}). "
                        "Run with sudo/pkexec or add a udev rule for VID 0e8d."
                    )
                elif "busy" in err_low or "errno 16" in err_low:
                    self.last_driver_warning = (
                        f"MediaTek USB device{vp} detected, but another driver/ModemManager locked it ({err_msg}). "
                        "Stop ModemManager or run with sudo."
                    )
                else:
                    detail = f" ({err_msg})" if err_msg else ""
                    self.last_driver_warning = (
                        f"MediaTek USB device{vp} detected, but Linux could not claim raw USB access{detail}. "
                        "Check udev permissions for VID 0e8d or run with sudo."
                    )
            self.debug(self.last_driver_warning)
        else:
            self.debug("Couldn't detect the device. Is it connected ?")
        self.connected = False
        return False

    def close(self, reset=False):
        self.rxleft = bytearray()
        if self.connected:
            try:
                if reset and not (sys.platform.startswith('win32') or sys.platform.startswith('darwin')):
                    self.device.reset()
                    if not self.device.is_kernel_driver_active(0):
                        self.device.attach_kernel_driver(0)
            except Exception as err:
                self.debug(str(err))
            try:
                usb.util.dispose_resources(self.device)
            except Exception:
                pass
            try:
                del self.device
            except Exception:
                pass
            if reset and not (sys.platform.startswith('win32') or sys.platform.startswith('darwin')):
                time.sleep(1.0)
            self.connected = False

    def drain(self, limit=0.15):
        """Discard any pending IN packets or buffered RX bytes without blocking."""
        self.rxleft = bytearray()
        while not self.queue.empty():
            try:
                self.queue.get_nowait()
            except Exception:
                break
        if not self.connected or self.EP_IN is None:
            return
        maxinsize = max(64, int(getattr(self.EP_IN, "wMaxPacketSize", 64) or 64))
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            try:
                data = self.EP_IN.read(maxinsize, timeout=20)
                if not data:
                    break
            except usb.core.USBError as err:
                err_low = str(getattr(err, "strerror", None) or err).lower()
                if "timed out" in err_low:
                    break
                if "no such device" in err_low or "entity not found" in err_low:
                    self.connected = False
                break
            except Exception:
                break

    def write(self, command, pktsize=None):
        if pktsize is None:
            pktsize = self.EP_OUT.wMaxPacketSize
        if isinstance(command, str):
            command = bytes(command, 'utf-8')
        pos = 0
        if command != b'':
            i = 0
            while pos < len(command):
                try:
                    ctr = self.EP_OUT.write(command[pos:pos + pktsize])
                    if ctr <= 0:
                        self.info(ctr)
                    else:
                        pos += ctr
                except Exception as err:
                    self.debug(str(err))
                    i += 1
                    if i == 3:
                        return False
                    pass
        else:
            try:
                self.EP_OUT.write(b'')
            except usb.core.USBError as err:
                error = str(err.strerror)
                if "timeout" in error:
                    try:
                        self.EP_OUT.write(b'')
                    except Exception as err:
                        self.debug(str(err))
                        return False
                return True
        self.verify_data(bytearray(command), "TX:")
        return True

    def get_read_packetsize(self):
        return self.EP_IN.wMaxPacketSize

    def get_write_packetsize(self):
        return self.EP_OUT.wMaxPacketSize

    def usbread(self, resplen=None, maxtimeout=100, w_max_packet_size=None):
        endearly = False
        if resplen is None:
            endearly = True
            resplen = self.maxsize
        if resplen <= 0:
            self.info("Warning !")
        res = bytearray()
        timeout = 0
        loglevel = self.loglevel
        epr = self.EP_IN.read
        q = self.queue
        b = self.buffer
        if w_max_packet_size is None:
            w_max_packet_size = self.EP_IN.wMaxPacketSize
        extend = res.extend
        fast = self.fast
        bytestoread = resplen
        while bytestoread > 0:
            bytestoread = resplen - len(res) if len(res) < resplen else 0
            if not q.empty():
                extend(q.get(bytestoread))
            if bytestoread <= 0:
                break
            if self.rxleft:
                take = bytes(self.rxleft[:bytestoread])
                del self.rxleft[:len(take)]
                extend(take)
                if endearly:
                    break
                continue
            try:
                req_sz = w_max_packet_size
                if fast:
                    req_sz = max(
                        w_max_packet_size,
                        min(0x10000, ((bytestoread + w_max_packet_size - 1) // w_max_packet_size) * w_max_packet_size)
                    )
                dt = epr(req_sz, self.timeout)
                rlen = len(dt)
                if rlen > bytestoread:
                    if loglevel == logging.DEBUG:
                        self.debug(f"USB long packet {rlen} vs {bytestoread}: {bytes(dt).hex()}")
                    self.rxleft.extend(dt[bytestoread:])
                    dt = dt[:bytestoread]
                    rlen = bytestoread
                extend(dt)
                if endearly and rlen != 0:
                    break
                if rlen < req_sz and maxtimeout == -1:
                    break
            except usb.core.USBError as e:
                error = str(e.strerror or e)
                if "timed out" in error:
                    self.debug("Timed out")
                    if timeout == maxtimeout:
                        return b""
                    timeout += 1
                    pass
                elif "Overflow" in error:
                    self.error("USB Overflow")
                    return b""
                elif "No such device" in error or "Entity not found" in error:
                    self.error("Device disconnected")
                    self.connected = False
                    return b""
                else:
                    self.info(repr(e))
                    return b""

        if loglevel == logging.DEBUG:
            self.debug("USB " + inspect.currentframe().f_back.f_code.co_name + ": length(" + hex(resplen) + ")")
            if self.loglevel == logging.DEBUG:
                self.verify_data(res[:resplen], "RX:")
        return res[:resplen]

    def ctrl_transfer(self, bm_request_type, b_request, w_value=0, w_index=0, data_or_w_length=None):
        ret = self.device.ctrl_transfer(bmRequestType=bm_request_type, bRequest=b_request,
                                        wValue=w_value, wIndex=w_index,
                                        data_or_wLength=data_or_w_length)
        return ret[0] | (ret[1] << 8)

    class DeviceClass:
        vid = 0
        pid = 0

        def __init__(self, vid, pid):
            self.vid = vid
            self.pid = pid

    def detectdevices(self):
        dev = usb.core.find(find_all=True, backend=self.backend)
        ids = [self.DeviceClass(cfg.idVendor, cfg.idProduct) for cfg in dev]
        return ids

    def is_link_present(self) -> bool:
        if not self.connected or self.device is None:
            return False
        try:
            vid = getattr(self.device, "idVendor", None)
            pid = getattr(self.device, "idProduct", None)
            bus = getattr(self.device, "bus", None)
            address = getattr(self.device, "address", None)
            kwargs = {"find_all": True, "backend": self.backend}
            if vid is not None:
                kwargs["idVendor"] = vid
            if pid is not None:
                kwargs["idProduct"] = pid
            devices = list(usb.core.find(**kwargs) or [])
            if not devices:
                return False
            if bus is not None and address is not None:
                return any(
                    getattr(d, "bus", None) == bus and getattr(d, "address", None) == address
                    for d in devices
                )
            return True
        except Exception:
            return False

    def usbwrite(self, data, pktsize=None):
        if pktsize is None:
            pktsize = len(data)
        res = self.write(data, pktsize)
        return res

    def usbreadwrite(self, data, resplen):
        self.usbwrite(data)
        res = self.usbread(resplen)
        return res


class ScsiCmds(Enum):
    SC_TEST_UNIT_READY = 0x00,
    SC_REQUEST_SENSE = 0x03,
    SC_FORMAT_UNIT = 0x04,
    SC_READ_6 = 0x08,
    SC_WRITE_6 = 0x0a,
    SC_INQUIRY = 0x12,
    SC_MODE_SELECT_6 = 0x15,
    SC_RESERVE = 0x16,
    SC_RELEASE = 0x17,
    SC_MODE_SENSE_6 = 0x1a,
    SC_START_STOP_UNIT = 0x1b,
    SC_SEND_DIAGNOSTIC = 0x1d,
    SC_PREVENT_ALLOW_MEDIUM_REMOVAL = 0x1e,
    SC_READ_FORMAT_CAPACITIES = 0x23,
    SC_READ_CAPACITY = 0x25,
    SC_WRITE_10 = 0x2a,
    SC_VERIFY = 0x2f,
    SC_READ_10 = 0x28,
    SC_SYNCHRONIZE_CACHE = 0x35,
    SC_READ_TOC = 0x43,
    SC_READ_HEADER = 0x44,
    SC_MODE_SELECT_10 = 0x55,
    SC_MODE_SENSE_10 = 0x5a,
    SC_READ_12 = 0xa8,
    SC_WRITE_12 = 0xaa,
    SC_PASCAL_MODE = 0xff


command_block_wrapper = [
    ('dCBWSignature', '4s'),
    ('dCBWTag', 'I'),
    ('dCBWDataTransferLength', 'I'),
    ('bmCBWFlags', 'B'),
    ('bCBWLUN', 'B'),
    ('bCBWCBLength', 'B'),
    ('CBWCB', '16s'),
]
command_block_wrapper_len = 31

command_status_wrapper = [
    ('dCSWSignature', '4s'),
    ('dCSWTag', 'I'),
    ('dCSWDataResidue', 'I'),
    ('bCSWStatus', 'B')
]
command_status_wrapper_len = 13


class Scsi:
    SC_READ_NV = 0xf0
    SC_SWITCH_STATUS = 0xf1
    SC_SWITCH_PORT = 0xf2
    SC_MODEM_STATUS = 0xf4
    SC_SHOW_PORT = 0xf5
    SC_MODEM_DISCONNECT = 0xf6
    SC_MODEM_CONNECT = 0xf7
    SC_DIAG_RUT = 0xf8
    SC_READ_BATTERY = 0xf9
    SC_READ_IMAGE = 0xfa
    SC_ENABLE_ALL_PORT = 0xfd
    SC_MASS_STORGE = 0xfe
    SC_ENTER_DOWNLOADMODE = 0xff
    SC_ENTER_FTMMODE = 0xe0
    SC_SWITCH_ROOT = 0xe1
    SC_MODE_SWITCH = 0xD6


    def __init__(self, loglevel=logging.INFO, vid=None, pid=None, interface=-1):
        self.vid = vid
        self.pid = pid
        self.interface = interface
        self.ctrlinterface = None
        self.Debug = False
        self.usb = None
        self.loglevel = loglevel

    def connect(self):
        self.usb = UsbClass(loglevel=self.loglevel, portconfig=[self.vid, self.pid, self.interface], devclass=8)
        if self.usb.connect():
            self.usb.connected = True
            return True
        return False

    def send_mass_storage_command(self, lun, cdb, direction, data_length):
        global tag
        cmd = cdb[0]
        if 0 <= cmd < 0x20:
            cdb_len = 6
        elif 0x20 <= cmd < 0x60:
            cdb_len = 10
        elif 0x60 <= cmd < 0x80:
            cdb_len = 0
        elif 0x80 <= cmd < 0xA0:
            cdb_len = 16
        elif 0xA0 <= cmd < 0xC0:
            cdb_len = 12
        else:
            cdb_len = 6

        if len(cdb) != cdb_len:
            print("Error, cdb length doesn't fit allowed cbw packet length")
            return 0

        if (cdb_len == 0) or (cdb_len > command_block_wrapper_len):
            print("Error, invalid data packet length, should be max of 31 bytes.")
            return 0
        else:
            data = write_object(command_block_wrapper, b"USBC", tag, data_length, direction, lun, cdb_len, cdb)[
                'raw_data']
            if len(data) != 31:
                print("Error, invalid data packet length, should be 31 bytes, but length is %d" % len(data))
                return 0
            tag += 1
            self.usb.write(data, 31)
        return tag

    def send_htc_adbenable(self):
        print("Sending HTC adb enable command")
        common_cmnd = b"\x16htc\x80\x01"
        lun = 0
        datasize = common_cmnd[4]
        timeout = 5000
        ret_tag = self.send_mass_storage_command(lun, common_cmnd, USB_DIR_IN, datasize)
        ret_tag += self.send_mass_storage_command(lun, common_cmnd, USB_DIR_IN, datasize)
        if datasize > 0:
            data = self.usb.read(datasize, timeout)
            print(f"DATA: {hexlify(data).decode('utf-8')}")
        print("Sent HTC adb enable command")

    def send_htc_ums_adbenable(self):
        print("Sending HTC ums adb enable command")
        brequesttype = USB_DIR_IN | USB_TYPE_VENDOR | USB_RECIP_DEVICE
        brequest = 0xa0
        wvalue = 1
        windex = 0
        w_length = 1
        ret = self.usb.ctrl_transfer(brequesttype, brequest, wvalue, windex, w_length)
        print("Sent HTC ums adb enable command: %x" % ret)

    def send_zte_adbenable(self):
        common_cmnd = b"\x86zte\x80\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
        common_cmnd2 = b"\x86zte\x80\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
        lun = 0
        datasize = common_cmnd[4]
        timeout = 5000
        ret_tag = self.send_mass_storage_command(lun, common_cmnd, USB_DIR_IN, datasize)
        ret_tag += self.send_mass_storage_command(lun, common_cmnd, USB_DIR_IN, datasize)
        ret_tag = self.send_mass_storage_command(lun, common_cmnd2, USB_DIR_IN, datasize)
        ret_tag += self.send_mass_storage_command(lun, common_cmnd2, USB_DIR_IN, datasize)
        if datasize > 0:
            data = self.usb.read(datasize, timeout)
            print(f"DATA: {hexlify(data).decode('utf-8')}")
        print("Send HTC adb enable command")

    def send_fih_adbenable(self):
        if self.usb.connect():
            print("Sending FIH adb enable command")
            datasize = 0x24
            common_cmnd = bytes([self.SC_SWITCH_PORT]) + b"FI1" + pack("<H", datasize)
            lun = 0
            timeout = 5000
            ret_tag = None
            ret_tag += self.send_mass_storage_command(lun, common_cmnd, USB_DIR_IN, 0x600)
            if datasize > 0:
                data = self.usb.read(datasize, timeout)
                print(f"DATA: {hexlify(data).decode('utf-8')}")
            print("Sent FIH adb enable command")
            self.usb.close()

    def send_alcatel_adbenable(self):
        if self.usb.connect():
            print("Sending alcatel adb enable command")
            datasize = 0x24
            common_cmnd = b"\x16\xf9\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            lun = 0
            timeout = 5000
            self.send_mass_storage_command(lun, common_cmnd, USB_DIR_IN, 0x600)
            if datasize > 0:
                data = self.usb.read(datasize, timeout)
                print(f"DATA: {hexlify(data).decode('utf-8')}")
            print("Sent alcatel adb enable command")
            self.usb.close()

    def send_fih_root(self):
        if self.usb.connect():
            print("Sending FIH root command")
            datasize = 0x24
            common_cmnd = bytes([self.SC_SWITCH_ROOT]) + b"FIH" + pack("<H", datasize)
            lun = 0
            timeout = 5000
            ret_tag = self.send_mass_storage_command(lun, common_cmnd, USB_DIR_IN, 0x600)
            ret_tag += self.send_mass_storage_command(lun, common_cmnd, USB_DIR_IN, 0x600)
            if datasize > 0:
                data = self.usb.read(datasize, timeout)
                print(f"DATA: {hexlify(data).decode('utf-8')}")
            print("Sent FIH root command")
            self.usb.close()

    def close(self):
        self.usb.close()
        return True
