import time
import sys
import logging
import threading
from queue import Queue

import serial
import serial.tools.list_ports
import inspect
from mtkclient.Library.Connection.devicehandler import DeviceClass

if sys.platform != "win32":
    import termios


def _reset_input_buffer():
    return


def _reset_input_buffer_org(self):
    if sys.platform != "win32":
        return termios.tcflush(self.fd, termios.TCIFLUSH)


class SerialClass(DeviceClass):

    def __init__(self, loglevel=logging.INFO, portconfig=None, devclass=-1):
        super().__init__(loglevel, portconfig, devclass)
        self.is_serial = True
        self.device = None
        self.portname = "DETECT"
        self.port = None
        self.vid = None
        self.pid = None
        self._port_ids = {}
        self.queue = Queue()

    def connect(self, ep_in=-1, ep_out=-1):
        if self.connected:
            self.close()
            self.connected = False

        ports = self.detectdevices()
        if ports:
            if self.portname != "DETECT":
                if self.portname not in ports:
                    self.info("{} not in detected ports: {}".format(self.portname, ports))
                    return False
                port = ports[ports.index(self.portname)]
            else:
                port = ports[0]
            self.debug("Got port: {}, initializing".format(port))
            try:
                self.device = serial.Serial(port=port, baudrate=921600, bytesize=serial.EIGHTBITS,
                                            parity=serial.PARITY_NONE, stopbits=serial.STOPBITS_ONE,
                                            timeout=0.5, write_timeout=0.5,
                                            xonxoff=False, dsrdtr=False, rtscts=False)
            except Exception:
                self.device = serial.Serial(port=port, baudrate=115200, bytesize=serial.EIGHTBITS,
                                            parity=serial.PARITY_NONE, stopbits=serial.STOPBITS_ONE,
                                            timeout=0.5, write_timeout=0.5,
                                            xonxoff=False, dsrdtr=False, rtscts=False)
            self.portname = port
            self.port = port
            self.vid, self.pid = self._port_ids.get(port, (None, None))
        else:
            return False
        self.device._reset_input_buffer = _reset_input_buffer
        try:
            if not self.device.is_open:
                self.device.open()
        except Exception as e:
            self.debug(e)
        self.device._reset_input_buffer = _reset_input_buffer_org
        self.connected = bool(self.device and self.device.is_open)
        return self.connected

    def setportname(self, portname: str):
        self.portname = portname

    def set_fast_mode(self, enabled):
        pass

    def change_baud(self):
        print("Changing Baudrate")
        self.write(b'\xD2' + b'\x02' + b'\x01')
        self.read(1)
        self.write(b'\x5a')
        self.device.baudrate = 460800
        time.sleep(0.2)
        for i in range(10):
            self.write(b'\xc0')
            self.read(1)
            time.sleep(0.02)
        self.write(b'\x5a')
        self.read(1)

    def close(self, reset=False):
        if self.connected:
            try:
                if self.device is not None:
                    self.device.close()
            except Exception:
                pass
            self.device = None
            self.connected = False

    def is_link_present(self) -> bool:
        dev = self.device
        if not self.connected or dev is None:
            return False
        try:
            if not getattr(dev, "is_open", False):
                return False
            _ = dev.in_waiting
        except Exception:
            return False
        port_name = self.portname or self.port
        if port_name and port_name != "DETECT":
            try:
                active_ports = {p.device for p in serial.tools.list_ports.comports()}
                if port_name not in active_ports:
                    return False
            except Exception:
                return False
        return True

    def drain(self, limit=0.2):
        if not self.connected or self.device is None:
            return
        deadline = time.monotonic() + limit
        try:
            while time.monotonic() < deadline:
                avail = getattr(self.device, "in_waiting", 0)
                if avail <= 0:
                    break
                self.device.read(min(avail, 4096))
        except Exception:
            pass

    def detectdevices(self):
        ids = []
        self._port_ids = {}
        is_darwin = sys.platform.startswith('darwin')
        for port in serial.tools.list_ports.comports():
            if is_darwin and port.device.startswith('/dev/tty.'):
                continue
            for usbid in self.portconfig:
                if port.vid == usbid and port.pid in self.portconfig[usbid]:
                    self.info(f"Detected {hex(port.vid)}:{hex(port.pid)} device at: {port.device}")
                    if port.device not in ids:
                        ids.append(port.device)
                        self._port_ids[port.device] = (port.vid, port.pid)
                elif ("ttyUSB" in port.device or "ttyACM" in port.device or "cu.usbmodem" in port.device) and port.vid == usbid:
                    if port.device not in ids:
                        ids.append(port.device)
                        self._port_ids[port.device] = (port.vid, port.pid)
        return sorted(ids)

    def set_line_coding(self, baudrate=None, parity=0, databits=8, stopbits=1):
        try:
            if baudrate is not None:
                self.device.baudrate = baudrate
            self.device.parity = serial.PARITY_NONE if parity == 0 else parity
            self.device.stopbits = stopbits
            self.device.bytesize = databits
        except Exception:
            pass
        self.debug("Linecoding set")

    def setbreak(self):
        self.device.send_break()
        self.debug("Break set")

    def setcontrollinestate(self, rts=None, dtr=None, is_ftdi=False):
        if rts is not None:
            self.device.rts = bool(rts)
        if dtr is not None:
            self.device.dtr = bool(dtr)
        self.debug("Linecoding set")

    def write(self, command, pktsize=None):
        if pktsize is None:
            pktsize = 16384
        if isinstance(command, str):
            command = bytes(command, 'utf-8')
        pos = 0
        if command == b'':
            try:
                self.device.write(b'')
            except Exception as err:
                error = str(err)
                if "timeout" in error:
                    try:
                        self.device.write(b'')
                    except Exception as err:
                        self.debug(str(err))
                        return False
                return True
        else:
            i = 0
            while pos < len(command):
                try:
                    ctr = self.device.write(command[pos:pos + pktsize])
                    if ctr <= 0:
                        self.info(ctr)
                    pos += pktsize
                except Exception as err:
                    self.debug(str(err))
                    i += 1
                    if i == 3:
                        return False
                    pass
        self.verify_data(bytearray(command), "TX:")
        return True

    def read(self, length=None, timeout=-1):
        if timeout == -1:
            timeout = self.timeout
        if length is None:
            length = self.device.in_waiting
            if length == 0:
                return b""
        return self.usbread(resplen=length, maxtimeout=timeout)

    def get_device(self):
        return self.device

    def get_read_packetsize(self):
        return 0x200

    def get_write_packetsize(self):
        return 0x200

    def flush(self):
        if self.get_device() is not None:
            return self.device.flush()
        return None

    def usbread(self, resplen=None, maxtimeout=0, timeout=0, w_max_packet_size=None):
        if timeout == 0 and maxtimeout != 0:
            timeout = maxtimeout / 1000
        if timeout < 0.02:
            timeout = 0.02
        if resplen is None:
            resplen = self.device.in_waiting

        retry_empty_reads = resplen is not None and resplen > 1
        read_deadline = (
            time.monotonic() + max(timeout, 0.25)
            if retry_empty_reads
            else None
        )
        read_timeout = (
            min(timeout, 0.05)
            if retry_empty_reads
            else timeout
        )
        res = bytearray()
        loglevel = self.loglevel
        if self.device is None:
            return b""
        self.device.timeout = read_timeout
        epr = self.device.read
        q = self.queue
        extend = res.extend
        bytestoread = resplen
        while bytestoread:
            bytestoread = resplen - len(res) if len(res) < resplen else 0
            if not q.empty():
                data = q.get(bytestoread)
                extend(data)
            if bytestoread <= 0:
                break
            try:
                val = epr(bytestoread)
                if len(val) == 0:
                    if (
                        retry_empty_reads
                        and time.monotonic() < read_deadline
                    ):
                        time.sleep(0.005)
                        continue
                    break
                if len(val) > bytestoread:
                    self.warning("Buffer overflow")
                    q.put(val[bytestoread:])
                    extend(val[:bytestoread])
                else:
                    extend(val)
            except Exception as e:
                error = str(e)
                if "timed out" in error:
                    if timeout is None:
                        return b""
                    self.debug("Timed out")
                    if timeout == 10:
                        return b""
                    timeout += 1
                    pass
                elif "Overflow" in error:
                    self.error("USB Overflow")
                    return b""
                else:
                    self.info(repr(e))
                    return b""

        if loglevel == logging.DEBUG:
            self.debug("SERIAL " + inspect.currentframe().f_back.f_code.co_name + ": length(" + hex(resplen) + ")")
            if self.loglevel == logging.DEBUG:
                self.verify_data(res[:resplen], "RX:")
        return res[:resplen]

    def usbwrite(self, data, pktsize=None):
        if pktsize is None:
            pktsize = len(data)
        res = self.write(data, pktsize)
        self.device.flush()
        return res

    def usbreadwrite(self, data, resplen):
        self.usbwrite(data)
        self.device.flush()
        res = self.usbread(resplen)
        return res


class WinSerialClass(SerialClass):
    """MediaTek VCOM port on Windows.

    pyserial re-applies the whole port configuration whenever timeout, baudrate,
    RTS or DTR is assigned. While the DA is starting that request fails with
    ERROR_GEN_FAILURE (31), so the port is configured once, when it is opened,
    and never touched again. Waiting is done by looping over short reads.
    """

    READ_SLICE = 0.05       # seconds a single read may block
    WRITE_TIMEOUT = 10
    DEFAULT_WAIT = 100.0    # same patience as the raw USB transport
    CHUNK = 0x8000

    def __init__(self, loglevel=logging.INFO, portconfig=None, devclass=-1):
        super().__init__(loglevel, portconfig, devclass)
        self._io_lock = threading.Lock()
        self.last_open_error = None

    def connect(self, ep_in=-1, ep_out=-1):
        self.close()
        ports = self.detectdevices()
        if self.portname != "DETECT":
            ports = [port for port in ports if port == self.portname]
        if not ports:
            self.last_open_error = None
            return False
        port = ports[0]
        try:
            device = serial.Serial(port=port, baudrate=921600, timeout=self.READ_SLICE,
                                   write_timeout=self.WRITE_TIMEOUT)
        except (OSError, ValueError) as err:
            self.last_open_error = f"{port}: {err}"
            return False
        self.last_open_error = None
        try:
            device.set_buffer_size(rx_size=0x100000, tx_size=0x20000)
        except Exception as err:
            self.debug(f"Could not enlarge the serial buffers: {err}")
        self.device = device
        self.portname = self.port = port
        self.vid, self.pid = self._port_ids.get(port, (None, None))
        self.connected = True
        return True

    def close(self, reset=False):
        # May be called from the UI thread while a transfer is running, so stop
        # that transfer first and only then release the handle.
        device, self.device = self.device, None
        self.connected = False
        if device is None:
            return
        for cancel in (device.cancel_read, device.cancel_write):
            try:
                cancel()
            except Exception:
                pass
        locked = self._io_lock.acquire(timeout=2)
        try:
            device.close()
        except Exception as err:
            self.debug(f"Closing {self.port} failed: {err}")
        finally:
            if locked:
                self._io_lock.release()

    def set_line_coding(self, baudrate=None, parity=0, databits=8, stopbits=1):
        pass

    def setcontrollinestate(self, rts=None, dtr=None, is_ftdi=False):
        pass

    def flush(self):
        pass

    def get_read_packetsize(self):
        return self.CHUNK

    def get_write_packetsize(self):
        return self.CHUNK

    def _failed(self, action, err):
        if self.device is not None:
            self.error(f"COM port {action} failed: {err}")
        self.connected = False

    def write(self, command, pktsize=None):
        # Never resend after an error: part of the data may already be with the
        # phone, and a repeat would shift everything that follows.
        data = command.encode("utf-8") if isinstance(command, str) else bytes(command)
        for pos in range(0, len(data), self.CHUNK):
            chunk = data[pos:pos + self.CHUNK]
            with self._io_lock:
                device = self.device
                if device is None:
                    return False
                try:
                    written = device.write(chunk)
                except Exception as err:
                    self._failed("write", err)
                    return False
            if written != len(chunk):
                self._failed("write", f"only {written} of {len(chunk)} bytes were sent")
                return False
        return True

    def usbwrite(self, data, pktsize=None):
        return self.write(data)

    def _read_slice(self, length):
        """One read of at most READ_SLICE seconds; None when the port is gone."""
        with self._io_lock:
            if self.device is None:
                return None
            try:
                return self.device.read(length)
            except Exception as err:
                self._failed("read", err)
                return None

    def _receive(self, length, wait):
        res = bytearray()
        deadline = time.monotonic() + wait
        while len(res) < length:
            data = self._read_slice(length - len(res))
            if data is None:
                break
            if data:
                res.extend(data)
                deadline = time.monotonic() + wait
            elif time.monotonic() >= deadline:
                break
        return bytes(res)

    def read(self, length=None, timeout=-1):
        """Return up to length bytes; timeout is in milliseconds."""
        if length is None:
            length = self.maxsize
        return self._receive(length, (self.timeout if timeout == -1 else timeout) / 1000)

    def usbread(self, resplen=None, maxtimeout=None, timeout=0, w_max_packet_size=None):
        """Return exactly resplen bytes, or b"" when they do not arrive."""
        if resplen is None:
            return self.read()
        wait = self.DEFAULT_WAIT if maxtimeout is None else max(0.1, maxtimeout / 1000)
        res = self._receive(resplen, wait)
        return res if len(res) == resplen else b""

    def drain(self, limit=0.3):
        """Drop incoming bytes until the phone has been quiet for one read slice."""
        deadline = time.monotonic() + limit
        while self._read_slice(0x1000) and time.monotonic() < deadline:
            pass
