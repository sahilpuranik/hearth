"""Minimal serial port: uses pyserial if installed, else raw termios (macOS/Linux).

Keeping a no-dependency path means the demo laptop can't be broken by a
missing package.
"""
import os

DEFAULT_PORT = os.environ.get("HEARTH_PORT", "/dev/cu.wchusbserial210")


class _TermiosPort:
    def __init__(self, path, baud=115200):
        import termios

        self.fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        a = termios.tcgetattr(self.fd)
        a[0] = 0  # iflag
        a[1] = 0  # oflag
        a[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
        a[3] = 0  # lflag: raw
        speed = getattr(termios, f"B{baud}")
        a[4] = a[5] = speed
        termios.tcsetattr(self.fd, termios.TCSANOW, a)
        self._buf = b""

    def read_lines(self):
        try:
            chunk = os.read(self.fd, 4096)
        except BlockingIOError:
            chunk = b""
        self._buf += chunk
        *lines, self._buf = self._buf.split(b"\n")
        return [ln.decode(errors="replace").strip() for ln in lines if ln.strip()]

    def write_line(self, s):
        data = (s + "\n").encode()
        while data:
            try:
                n = os.write(self.fd, data)
                data = data[n:]
            except BlockingIOError:
                pass

    def close(self):
        try:
            os.close(self.fd)
        except OSError:
            pass


class _PySerialPort:
    def __init__(self, path, baud=115200):
        import serial

        self.s = serial.Serial(path, baud, timeout=0)
        self._buf = b""

    def read_lines(self):
        self._buf += self.s.read(4096)
        *lines, self._buf = self._buf.split(b"\n")
        return [ln.decode(errors="replace").strip() for ln in lines if ln.strip()]

    def write_line(self, s):
        self.s.write((s + "\n").encode())

    def close(self):
        self.s.close()


def open_port(path=DEFAULT_PORT, baud=115200):
    try:
        import serial  # noqa: F401

        return _PySerialPort(path, baud)
    except ImportError:
        return _TermiosPort(path, baud)
