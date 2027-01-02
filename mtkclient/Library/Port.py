import os
import sys
import logging
import time
from binascii import hexlify
from struct import pack
from mtkclient.Library.gui_utils import LogBase, logsetup
from mtkclient.Library.Connection.usblib import UsbClass
from mtkclient.Library.Connection.seriallib import SerialClass, WinSerialClass


class Port(metaclass=LogBase):
    CONNECTION_MODES = ("auto", "usbdk", "com")
    BROM_PIDS = (0x3, 0xF200, 0xD1E9, 0xD1E2, 0xD1EC, 0xD1DD)

    class DeviceClass:
        vid = 0
        pid = 0

        def __init__(self, vid, pid):
            self.vid = vid
            self.pid = pid

    def __init__(self, mtk, portconfig, serialportname: str = None, loglevel=logging.INFO):
        self.__logger, self.info, self.debug, self.warning, self.error = logsetup(self, self.__logger,
                                                                                  loglevel, mtk.config.gui)
        self.config = mtk.config
        self.mtk = mtk
        self.serialportname = serialportname
        self.usb_cdc = UsbClass(portconfig=portconfig, loglevel=loglevel, devclass=10)
        serial_class = WinSerialClass if sys.platform.startswith('win32') else SerialClass
        self.serial_cdc = serial_class(portconfig=portconfig, loglevel=loglevel, devclass=10)
        self.connection_mode = "auto"
        if serialportname is not None and serialportname != "":
            self.cdc = self.serial_cdc
            self.cdc.setportname(serialportname)
        else:
            self.cdc = self.usb_cdc

        if loglevel == logging.DEBUG:
            logfilename = os.path.join("logs", "log.txt")
            fh = logging.FileHandler(logfilename, encoding='utf-8')
            self.__logger.addHandler(fh)
            self.__logger.setLevel(logging.DEBUG)
        else:
            self.__logger.setLevel(logging.INFO)

    def set_connection_mode(self, mode: str):
        if mode not in self.CONNECTION_MODES:
            raise ValueError(f"Unknown connection mode: {mode!r}")
        self.connection_mode = mode
        self.usb_cdc.usbdk_only = mode == "usbdk"
        self.cdc = self.serial_cdc if mode == "com" else self.usb_cdc

    def open_problem(self):
        """Why a phone that Windows can see could not be opened, or None."""
        if not sys.platform.startswith('win32'):
            return None
        if self.connection_mode != "com" and self.usb_cdc.open_blocked:
            return self.usb_cdc.open_blocked
        if self.connection_mode != "usbdk":
            return getattr(self.serial_cdc, "last_open_error", None)
        return None

    def _connectors(self, prefer_serial):
        if self.connection_mode == "com":
            return (self._try_connect_serial,)
        if self.connection_mode == "usbdk":
            return (self._try_connect_usb,)
        if prefer_serial:
            return (self._try_connect_serial, self._try_connect_usb)
        return (self._try_connect_usb, self._try_connect_serial)

    def usbread(self, *args, **kwargs):
        return self.cdc.usbread(*args, **kwargs)

    def usbwrite(self, *args, **kwargs):
        return self.cdc.usbwrite(*args, **kwargs)

    def close(self, *args, **kwargs):
        try:
            return self.cdc.close(*args, **kwargs)
        finally:
            if not self.serialportname:
                self.mtk.serialportname = None

    def rdword(self, *args, **kwargs):
        return self.cdc.rdword(*args, **kwargs)

    def rword(self, *args, **kwargs):
        return self.cdc.rword(*args, **kwargs)

    def rbyte(self, *args, **kwargs):
        return self.cdc.rbyte(*args, **kwargs)

    def detectusbdevices(self, *args, **kwargs):
        return self.cdc.detectdevices(*args, **kwargs)

    def is_link_present(self) -> bool:
        cdc = getattr(self, "cdc", None)
        if cdc is None:
            return False
        checker = getattr(cdc, "is_link_present", None)
        if callable(checker):
            return bool(checker())
        return bool(getattr(cdc, "connected", False))

    def usbreadwrite(self, *args, **kwargs):
        return self.cdc.usbreadwrite(*args, **kwargs)

    def _try_connect_usb(self):
        if self.serialportname:
            return False
        self.cdc = self.usb_cdc
        try:
            self.cdc.connected = bool(self.cdc.connect())
        except Exception as err:
            self.debug(f"USB connect error: {str(err)}")
            self.cdc.connected = False
        return self.cdc.connected

    def _try_connect_serial(self):
        if not (self.serialportname or sys.platform.startswith('win32') or sys.platform.startswith('darwin')):
            return False
        try:
            self.serial_cdc.setportname(self.serialportname or "DETECT")
            if self.serial_cdc.connect():
                self.cdc = self.serial_cdc
                self.mtk.serialportname = self.serial_cdc.portname
                port_label = "Windows VCOM serial" if sys.platform.startswith('win32') else "serial"
                self.info(f"Connected via {port_label} port: {self.serial_cdc.portname}")
                return True
        except Exception as err:
            self.debug(f"Serial connect error: {str(err)}")
            self.serial_cdc.connected = False
        return False

    def wait_for_device(self, max_attempts=300, interval=2, wait=True, prefer_serial=False, quiet=False):
        for attempt in range(max_attempts):
            connectors = self._connectors(prefer_serial)
            for connector in connectors:
                if connector():
                    break

            if not self.cdc.connected and getattr(self.usb_cdc, "last_driver_warning", None):
                # Opening can fail once while Windows is still setting the device
                # up, so only report it there when this wait is about to give up.
                if sys.platform.startswith('win32') and not (wait and attempt == max_attempts - 1):
                    self.debug(self.usb_cdc.last_driver_warning)
                else:
                    self.warning(self.usb_cdc.last_driver_warning)
                self.usb_cdc.last_driver_warning = None

            if self.cdc.connected:
                return True
            if not wait:
                return False
            if not quiet:
                if attempt == 0:
                    self.info("Waiting for device... plug the powered-off phone with USB cable (PreLoader mode)")
                elif attempt % 15 == 0:
                    self.info(f"Still waiting for device... ({attempt * interval}s elapsed)")
            time.sleep(interval)
        return False

    def run_serial_handshake(self, retries=5):
        if isinstance(self.cdc, WinSerialClass):
            return self.run_vcom_handshake(retries)
        ep_out = self.cdc.write
        ep_in = self.cdc.read
        try:
            self.cdc.set_line_coding(921600, 0, 8, 1)
            self.cdc.setcontrollinestate(rts=True, dtr=True)
        except Exception:
            pass

        startcmd = b"\xa0\x0a\x50\x05"
        expected_echo = bytes(~b & 0xFF for b in startcmd)

        brom_pids = [0x3, 0xF200, 0xD1E9, 0xD1E2, 0xD1EC, 0xD1DD]
        if getattr(self.cdc, "pid", None) is not None and self.cdc.pid not in brom_pids:
            try:
                ep_in(None, timeout=15)
            except Exception:
                pass
            try:
                ep_out(b"\xa0")
                ep_in(None, timeout=30)
            except Exception:
                pass

        last_err = None
        for _ in range(retries):
            received = b""
            try:
                for idx, byte in enumerate(startcmd):
                    if not ep_out(bytes([byte])):
                        raise ValueError("Write failed")
                    echo = bytes(ep_in(1, timeout=300))
                    if idx == 0 and echo and (echo == b"\xa0" or echo.endswith(b"\xa0")):
                        try:
                            ep_in(None, timeout=20)
                        except Exception:
                            pass
                        self.info("Device detected :)")
                        return True
                    expected = ~byte & 0xFF
                    if idx == 0 and len(echo) > 1 and echo.endswith(bytes([expected])):
                        echo = echo[-1:]
                    if len(echo) != 1 or echo[0] != expected:
                        raise ValueError(f"Echo mismatch: got {echo!r}, expected {expected:02x}")
                    received += echo
                if received == expected_echo:
                    self.info("Device detected :)")
                    return True
            except Exception as serr:
                last_err = serr
                self.debug(str(serr))
                time.sleep(0.01)
            try:
                ep_in(None, timeout=20)
            except Exception:
                pass
        if last_err is not None:
            self.warning(f"Serial handshake failed after retries ({last_err})")
        return False

    def run_vcom_handshake(self, retries=5):
        """Handshake over the Windows COM port.

        The preloader repeats READY until it sees one 0xA0, which it swallows.
        It then allows 300 ms for A0 0A 50 05 and answers every byte with its
        complement. An 0xA0 received in the middle restarts it silently.
        The BROM has no such wake-up byte.
        """
        got = b""
        for _ in range(retries):
            self.cdc.drain(limit=0.05)
            if self.cdc.pid not in self.BROM_PIDS and not self.cdc.write(b"\xa0"):
                return False
            self.cdc.drain(limit=0.05)
            for idx, byte in enumerate(b"\xa0\x0a\x50\x05"):
                if not self.cdc.write(bytes([byte])):
                    return False
                got = self.cdc.read(1, timeout=100)
                if idx == 0 and got and (got == b"\xa0" or got.endswith(b"\xa0")):
                    # Commands are echoed unchanged, so the handshake is already done.
                    self.cdc.drain()
                    self.info("Device detected :)")
                    return True
                if got != bytes([byte ^ 0xFF]) and not (idx == 0 and got == b""):
                    break
            else:
                self.info("Device detected :)")
                return True
            # Already-handshaked PreLoader in command loop responds to GET_HW_CODE (0xFD).
            if getattr(self.cdc, "pid", None) not in self.BROM_PIDS and self.cdc.write(b"\xfd"):
                probe = self.cdc.read(5, timeout=100)
                if probe and probe.startswith(b"\xfd"):
                    self.cdc.drain(limit=0.05)
                    self.info("Device detected :)")
                    return True
            if not self.cdc.connected:
                return False
        self.warning(f"Serial handshake failed after retries (last answer: {got.hex() or 'none'})")
        return False

    def serial_handshake(self, maxtries=None, loop=0):
        if self.cdc.connected:
            try:
                if self.run_serial_handshake():
                    self.info("Handshake successful.")
                    return True
            except Exception as serr:
                self.debug(str(serr))
            if maxtries == 1:
                return False
        counter = 0
        while 1:
            try:
                if not self.cdc.connected:
                    self.wait_for_device(max_attempts=1, wait=False)
                if maxtries is not None and counter == maxtries:
                    break
                counter += 1
                if self.cdc.connected and self.run_serial_handshake():
                    self.info("Handshake successful.")
                    return True
                else:
                    if loop == 5:
                        sys.stdout.write('\n')
                        self.info("Hint:\n\nPower off the phone before connecting.\n" +
                                  "For brom mode, press and hold vol up, vol dwn, or all hw buttons and " +
                                  "connect usb.\n" +
                                  "For preloader mode, don't press any hw button and connect usb.\n"
                                  "If it is already connected and on, hold power for 10 seconds to reset.\n")
                        sys.stdout.write('\n')
                    if loop >= 10:
                        sys.stdout.write('.')
                    if loop >= 20:
                        sys.stdout.write('\n')
                        loop = 0
                    loop += 1
                    time.sleep(0.05)
                    sys.stdout.flush()

            except Exception as serr:
                if "access denied" in str(serr).lower():
                    self.warning(str(serr))
                self.debug(str(serr))
        return False

    def run_handshake(self, retries=5):
        ep_out = self.cdc.EP_OUT.write
        ep_in = self.cdc.EP_IN.read
        maxinsize = max(1, int(getattr(self.cdc.EP_IN, "wMaxPacketSize", 64) or 64))

        try:
            self.cdc.set_line_coding(921600, 0, 8, 1)
            self.cdc.setcontrollinestate(rts=True, dtr=True)
        except Exception:
            pass

        startcmd = b"\xa0\x0a\x50\x05"
        expected_echo = bytes(~b & 0xFF for b in startcmd)

        brom_pids = [0x3, 0xF200, 0xD1E9, 0xD1E2, 0xD1EC, 0xD1DD]
        if getattr(self.cdc, "pid", None) is not None and self.cdc.pid not in brom_pids:
            try:
                ep_in(maxinsize, timeout=15)
            except Exception:
                pass
            try:
                ep_out(b"\xa0", timeout=200)
                ep_in(maxinsize, timeout=30)
            except Exception:
                pass

        last_err = None
        for attempt in range(retries):
            received = b""
            try:
                for idx, byte in enumerate(startcmd):
                    written = ep_out(bytes([byte]), timeout=400)
                    if written != 1:
                        raise ValueError("Write failed")

                    echo = bytes(ep_in(maxinsize, timeout=400))
                    if idx == 0 and echo and (echo == b"\xa0" or echo.endswith(b"\xa0")):
                        try:
                            ep_in(maxinsize, timeout=20)
                        except Exception:
                            pass
                        self.info("Device detected :)")
                        return True
                    expected = ~byte & 0xFF
                    if idx == 0 and len(echo) > 1 and echo.endswith(bytes([expected])):
                        echo = echo[-1:]
                    if len(echo) != 1 or echo[0] != expected:
                        # Already-handshaked PreLoader in command loop responds to GET_HW_CODE (0xFD).
                        if idx == 0 and getattr(self.cdc, "pid", None) not in brom_pids:
                            try:
                                if ep_out(b"\xfd", timeout=150) == 1:
                                    probe = bytes(ep_in(maxinsize, timeout=150))
                                    if probe and b"\xfd" in probe:
                                        try:
                                            ep_in(maxinsize, timeout=50)
                                        except Exception:
                                            pass
                                        self.info("Device detected :)")
                                        return True
                            except Exception:
                                pass
                        raise ValueError(f"Echo mismatch: got {echo!r}, expected {expected:02x}")

                    received += echo

                if received == expected_echo:
                    self.info("Device detected :)")
                    return True

            except Exception as e:
                last_err = e
                self.debug(f"Handshake attempt {attempt + 1} failed: {e}")
                err_low = str(e).lower()
                if any(k in err_low for k in ("no such device", "disconnected", "entity not found")):
                    break
                time.sleep(0.01)

            try:
                ep_in(maxinsize, timeout=20)
            except Exception:
                pass

        self.warning(f"Handshake failed after retries ({last_err})")
        return False

    def handshake(self, maxtries=None, loop=0):
        if self.cdc.connected:
            try:
                if self.run_handshake():
                    return True
            except Exception as serr:
                self.debug(str(serr))
            if maxtries == 1:
                return False
        counter = 0

        while not self.cdc.connected:
            try:
                if maxtries is not None and counter == maxtries:
                    break
                counter += 1
                if self.wait_for_device(max_attempts=1, wait=False) and self.run_handshake():
                    return True
                else:
                    if loop == 5:
                        sys.stdout.write('\n')
                        self.info("Hint:\n\nPower off the phone before connecting.\n" +
                                  "For brom mode, press and hold vol up, vol dwn, or all hw buttons and " +
                                  "connect usb.\n" +
                                  "For preloader mode, don't press any hw button and connect usb.\n"
                                  "If it is already connected and on, hold power for 10 seconds to reset.\n")
                        sys.stdout.write('\n')
                    if loop >= 10:
                        sys.stdout.write('.')
                    if loop >= 20:
                        sys.stdout.write('\n')
                        loop = 0
                    loop += 1
                    time.sleep(0.3)
                    sys.stdout.flush()

            except Exception as serr:
                if "access denied" in str(serr):
                    self.warning(str(serr))
                self.debug(str(serr))
                pass
        return False

    def mtk_cmd(self, value, bytestoread=0, nocmd=False):
        resp = b""
        dlen = len(value)
        wr = self.usbwrite(value)
        time.sleep(0.05)
        if wr:
            if nocmd:
                cmdrsp = self.usbread(bytestoread)
                return cmdrsp
            else:
                cmdrsp = self.usbread(dlen)
                if cmdrsp[0] is not value[0]:
                    self.error(f"Cmd error :{hexlify(cmdrsp).decode('utf-8')}")
                    return -1
                if bytestoread > 0:
                    resp = self.usbread(bytestoread)
                return resp
        else:
            self.warning(f"Couldn't send :{hexlify(value).decode('utf-8')}")
            return resp

    def echo(self, data):
        if isinstance(data, int):
            data = pack(">I", data)
        if isinstance(data, bytes):
            data = [data]
        for val in data:
            self.usbwrite(val)
            tmp = self.usbread(len(val), maxtimeout=0)
            if val != tmp:
                return False
        return True
