"""plugins/oyun_fps.py - the running game's FPS, read from RivaTuner Statistics
Server's shared memory. Reads only what RivaTuner publishes; never touches the game."""
import ctypes
import struct
import sys

PLUGIN = {
    "name": "game_fps",
    "description": ("Tells the current FPS of the running game, GTA 6 or any other. Use for 'FPS ka\u00e7', "
                    "'oyun ka\u00e7 FPS', 'GTA'da FPS ka\u00e7'. Not for CPU or GPU temperature."),
    "parameters": {"type": "OBJECT", "properties": {}, "required": []},
}
HELP = ("RivaTuner is not running or shows no game. Tell the user to start MSI Afterburner or RivaTuner "
        "Statistics Server before the game.")


def parse(buf: bytes, now_ms: int) -> list:
    """[(name, fps, frame time in ms, pid)] of the programs drawing right now, newest first."""
    sig, version, size, offset, count = struct.unpack_from("<5I", buf, 0)
    if sig != 0x52545353 or version < 0x00020000 or size < 280:
        return []
    out = []
    for i in range(min(count, 256)):
        at = offset + i * size
        if at + 284 > len(buf):
            break
        pid = struct.unpack_from("<I", buf, at)[0]
        t0, t1, frames, frame_us = struct.unpack_from("<4I", buf, at + 268)
        age = (now_ms - t1) & 0xFFFFFFFF
        if not pid or t1 <= t0 or age > 3000:
            continue
        name = buf[at + 4:at + 264].split(b"\0")[0].decode("mbcs" if sys.platform == "win32" else "latin-1",
                                                            "replace")
        out.append((name.replace("/", "\\").split("\\")[-1], 1000.0 * frames / (t1 - t0),
                    frame_us / 1000.0, pid, age))
    return [o[:4] for o in sorted(out, key=lambda o: o[4])]


def read_shared():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenFileMappingW.restype = k.MapViewOfFile.restype = ctypes.c_void_p
    k.OpenFileMappingW.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p]
    k.MapViewOfFile.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
                                ctypes.c_size_t]
    k.UnmapViewOfFile.argtypes = k.CloseHandle.argtypes = [ctypes.c_void_p]
    h = k.OpenFileMappingW(4, 0, "RTSSSharedMemoryV2")            # FILE_MAP_READ
    if not h:
        return None
    try:
        view = k.MapViewOfFile(h, 4, 0, 0, 0)
        if not view:
            return None
        try:
            _s, _v, size, offset, count = struct.unpack("<5I", ctypes.string_at(view, 20))
            total = offset + size * min(count, 256)
            if _s != 0x52545353 or not 20 < total < 16_000_000:
                return None
            return ctypes.string_at(view, total)
        finally:
            k.UnmapViewOfFile(view)
    finally:
        k.CloseHandle(h)


def run(parameters: dict, player=None, session_memory=None) -> str:
    try:
        buf = read_shared()
        if not buf:
            return HELP
        seen = [a for a in parse(buf, ctypes.WinDLL("kernel32").GetTickCount() & 0xFFFFFFFF)
                if a[0].lower() not in ("python.exe", "pythonw.exe", "dwm.exe", "claude.exe", "chrome.exe")]
        if not seen:
            return HELP
        u = ctypes.WinDLL("user32")
        pid = ctypes.c_uint32()
        u.GetWindowThreadProcessId(ctypes.c_void_p(u.GetForegroundWindow()), ctypes.byref(pid))
        name, fps, ms, _pid = next((a for a in seen if a[3] == pid.value), seen[0])
        return f"{name}: {fps:.0f} FPS, frame time {ms:.1f} ms. Say the FPS in one short sentence."
    except Exception as e:
        return f"The FPS could not be read: {e}"
