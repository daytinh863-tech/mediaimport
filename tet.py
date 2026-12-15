import json
import plistlib
import re
import select
import shlex
import shutil
import socket
import struct
import subprocess
import threading
from pathlib import Path

import paramiko

USBMUXD_HOST = "127.0.0.1"
USBMUXD_PORT = 27015
CONFIG_FILE = Path(__file__).with_name("iphone_wda_proxy_config.json")
DEFAULT_VIDEO_PATH = r"C:\python\TIKTOK_AUTO3\output\video_test.mp4"


def normalize_udid(udid: str) -> str:
    return str(udid or "").replace("-", "").strip().lower()


def _load_config() -> dict:
    if CONFIG_FILE.is_file():
        try:
            return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def _usbmux_send_plist(sock: socket.socket, payload: dict, tag: int = 1) -> None:
    body = plistlib.dumps(payload)
    header = struct.pack("<IIII", 16 + len(body), 1, 8, tag)
    sock.sendall(header + body)


def _usbmux_recv_plist(sock: socket.socket) -> dict:
    hdr = bytearray()
    while len(hdr) < 16:
        chunk = sock.recv(16 - len(hdr))
        if not chunk:
            raise ConnectionError("usbmuxd đóng kết nối")
        hdr.extend(chunk)
    total_len, _ver, _msg, _tag = struct.unpack("<IIII", bytes(hdr))
    body_len = total_len - 16
    body = bytearray()
    while len(body) < body_len:
        chunk = sock.recv(body_len - len(body))
        if not chunk:
            raise ConnectionError("usbmuxd thiếu dữ liệu plist")
        body.extend(chunk)
    return plistlib.loads(bytes(body))


def _get_device_name(udid: str) -> str:
    """Lấy tên iPhone qua ideviceinfo nếu máy tính có cài libimobiledevice."""
    exe = shutil.which("ideviceinfo")
    if not exe:
        return ""
    try:
        res = subprocess.run(
            [exe, "-u", udid, "-k", "DeviceName"],
            capture_output=True,
            text=True,
            timeout=1.5,
        )
        if res.returncode == 0:
            return res.stdout.strip()
    except Exception:
        pass
    return ""


def get_usbmux_usb_devices() -> list[dict]:
    with socket.create_connection((USBMUXD_HOST, USBMUXD_PORT), timeout=3.0) as s:
        _usbmux_send_plist(
            s,
            {
                "MessageType": "ListDevices",
                "ClientVersionString": "iphone-dcim-sender",
                "ProgName": "iphone-dcim-sender",
            },
            tag=1,
        )
        resp = _usbmux_recv_plist(s)

    cfg = _load_config()
    slot_map = {
        normalize_udid(u): int(slot) + 1
        for u, slot in cfg.get("udid_slots", {}).items()
    }

    devices = []
    for item in resp.get("DeviceList", []):
        props = item.get("Properties") or {}
        if str(props.get("ConnectionType") or "") == "USB":
            udid = str(props.get("SerialNumber") or "").strip()
            dev_id = int(props.get("DeviceID") or 0)
            if udid and dev_id:
                devices.append(
                    {
                        "udid": udid,
                        "device_id": dev_id,
                        "name": _get_device_name(udid),
                        "config_slot": slot_map.get(normalize_udid(udid)),
                    }
                )
    return devices


def find_usbmux_device_id(udid: str) -> int:
    target = normalize_udid(udid)
    for dev in get_usbmux_usb_devices():
        if normalize_udid(dev["udid"]) == target:
            return dev["device_id"]
    raise RuntimeError(f"Không tìm thấy iPhone UDID {udid} trên USB.")


class UsbmuxTcpForwarder:
    """Mở tunnel USB riêng biệt trên cổng trống."""

    def __init__(self, udid: str, device_port: int = 22, local_port: int = 0):
        self.udid = udid
        self.device_port = device_port
        self.local_port = local_port
        self._stop_event = threading.Event()
        self._server_sock: socket.socket | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> int:
        find_usbmux_device_id(self.udid)
        self._stop_event.clear()

        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", self.local_port))
        self.local_port = srv.getsockname()[1]
        srv.listen(16)
        srv.settimeout(1.0)
        self._server_sock = srv

        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()
        return self.local_port

    def stop(self) -> None:
        self._stop_event.set()
        if self._server_sock:
            try:
                self._server_sock.close()
            except Exception:
                pass
            self._server_sock = None

    def _accept_loop(self) -> None:
        while not self._stop_event.is_set() and self._server_sock:
            try:
                client_sock, _ = self._server_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(
                target=self._bridge_connection, args=(client_sock,), daemon=True
            ).start()

    def _bridge_connection(self, client_sock: socket.socket) -> None:
        mux_sock = None
        try:
            dev_id = find_usbmux_device_id(self.udid)
            mux_sock = socket.create_connection((USBMUXD_HOST, USBMUXD_PORT), timeout=4.0)
            _usbmux_send_plist(
                mux_sock,
                {
                    "MessageType": "Connect",
                    "DeviceID": dev_id,
                    "PortNumber": socket.htons(self.device_port),
                    "ClientVersionString": "iphone-dcim-sender",
                    "ProgName": "iphone-dcim-sender",
                },
                tag=2,
            )
            resp = _usbmux_recv_plist(mux_sock)
            if resp.get("MessageType") != "Result" or int(resp.get("Number", -1)) != 0:
                raise ConnectionError(f"usbmuxd từ chối cổng {self.device_port}: {resp}")

            client_sock.settimeout(None)
            mux_sock.settimeout(None)

            while not self._stop_event.is_set():
                r, _, _ = select.select([client_sock, mux_sock], [], [], 30.0)
                if not r:
                    continue
                if client_sock in r:
                    data = client_sock.recv(65536)
                    if not data:
                        break
                    mux_sock.sendall(data)
                if mux_sock in r:
                    data = mux_sock.recv(65536)
                    if not data:
                        break
                    client_sock.sendall(data)
        except Exception:
            pass
        finally:
            for s in (mux_sock, client_sock):
                if s:
                    try:
                        s.close()
                    except Exception:
                        pass


def _ssh_exec(ssh: paramiko.SSHClient, cmd: str, timeout: float = 15.0) -> tuple[int, str, str]:
    full_cmd = f"export PATH=$PATH:/var/jb/usr/bin:/var/jb/bin:/usr/bin:/bin:/sbin:/usr/sbin; {cmd}"
    _stdin, stdout, stderr = ssh.exec_command(full_cmd, timeout=timeout)
    code = stdout.channel.recv_exit_status()
    out = stdout.read().decode("utf-8", errors="ignore").strip()
    err = stderr.read().decode("utf-8", errors="ignore").strip()
    return code, out, err


def _next_dcim_filename(sftp: paramiko.SFTPClient, dcim_dir: str, ext: str = ".MP4") -> str:
    """Tìm số thứ tự IMG_xxxx tiếp theo trong /var/mobile/Media/DCIM/100APPLE."""
    max_idx = 0
    try:
        for name in sftp.listdir(dcim_dir):
            m = re.match(r"^IMG_(\d{4,})\.", name, flags=re.IGNORECASE)
            if m:
                max_idx = max(max_idx, int(m.group(1)))
    except IOError:
        pass
    return f"IMG_{max_idx + 1:04d}{ext.upper()}"


def _connect_ssh(udid: str, username: str | None = None, password: str | None = None):
    cfg = _load_config()
    ssh_user = username or cfg.get("ssh_user", "mobile")
    ssh_pass = password or cfg.get("ssh_pass", "123456")

    forwarder = UsbmuxTcpForwarder(udid=udid, device_port=22, local_port=0)
    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())

    local_port = forwarder.start()
    try:
        ssh.connect(
            hostname="127.0.0.1",
            port=local_port,
            username=ssh_user,
            password=ssh_pass,
            timeout=8,
            banner_timeout=8,
            auth_timeout=8,
            look_for_keys=False,
            allow_agent=False,
        )
        return ssh, forwarder
    except Exception:
        ssh.close()
        forwarder.stop()
        raise


def send_video_to_camera_roll(
    local_video_path: str,
    udid: str,
    username: str | None = None,
    password: str | None = None,
) -> None:
    """Đẩy video vào Album Ảnh của iPhone qua công cụ mediaimport trên máy."""
    src = Path(local_video_path)
    if not src.is_file():
        raise FileNotFoundError(f"Không tìm thấy file video: {src}")

    ssh, forwarder = _connect_ssh(udid, username=username, password=password)
    try:
        if _ssh_exec(ssh, "command -v mediaimport")[0] != 0:
            raise RuntimeError("iPhone chưa có 'mediaimport'. Chạy lại và chọn [3] để cài.")

        tmp_dir = "/var/mobile/Media/Downloads"
        _ssh_exec(ssh, f"mkdir -p {shlex.quote(tmp_dir)}")
        remote_tmp = f"{tmp_dir}/{src.name}"

        sftp = ssh.open_sftp()
        try:
            sftp.put(str(src), remote_tmp)
        finally:
            sftp.close()

        code, out, err = _ssh_exec(
            ssh, f"mediaimport {shlex.quote(remote_tmp)}", timeout=120
        )
        if code != 0:
            raise RuntimeError(
                f"Import thất bại (mã {code}): {err or out}\nFile tạm còn ở {remote_tmp}"
            )
        _ssh_exec(ssh, f"rm -f {shlex.quote(remote_tmp)}")
        print(f"[{udid[:8]}] Đã import vào Album Ảnh: {src.name} ({out})")
    finally:
        ssh.close()
        forwarder.stop()


def install_mediaimport(udid: str, binary_path: str) -> None:
    """Chép file mediaimport (đã build và ký) vào iPhone jailbreak."""
    src = Path(binary_path)
    if not src.is_file():
        raise FileNotFoundError(f"Không tìm thấy file: {src}")

    password = _load_config().get("ssh_pass", "123456")
    ssh, forwarder = _connect_ssh(udid)
    try:
        remote_tmp = "/var/mobile/Media/Downloads/mediaimport"
        _ssh_exec(ssh, "mkdir -p /var/mobile/Media/Downloads")
        sftp = ssh.open_sftp()
        try:
            sftp.put(str(src), remote_tmp)
        finally:
            sftp.close()

        script = (
            "D=/usr/bin; [ -d /var/jb/usr/bin ] && D=/var/jb/usr/bin; "
            f"cp {remote_tmp} $D/mediaimport && chmod 755 $D/mediaimport"
        )
        code, out, err = _ssh_exec(
            ssh,
            f"printf '%s\\n' {shlex.quote(password)} | "
            f"sudo -S -p '' sh -c {shlex.quote(script)}",
        )
        if code != 0:
            raise RuntimeError(f"Cài mediaimport thất bại: {err or out}")
        _ssh_exec(ssh, f"rm -f {remote_tmp}")
        print(f"[{udid[:8]}] Đã cài mediaimport.")
    finally:
        ssh.close()
        forwarder.stop()


def clear_camera_roll(
    udid: str,
    username: str | None = None,
    password: str | None = None,
) -> None:
    """Xoá sạch toàn bộ ảnh/video trong Album Ảnh của iPhone theo UDID."""
    ssh, forwarder = _connect_ssh(udid, username=username, password=password)
    try:
        code, out, err = _ssh_exec(
            ssh,
            "killall -9 MobileSlideShow assetsd photolibraryd 2>/dev/null || true; "
            "sleep 0.5; "
            "rm -rf /var/mobile/Media/DCIM/* "
            "/var/mobile/Media/PhotoData/Photos.sqlite* "
            "/var/mobile/Media/PhotoData/MISC/DCIM_APPLE.plist "
            "/var/mobile/Media/PhotoData/Thumbnails/* 2>/dev/null || true; "
            "mkdir -p /var/mobile/Media/DCIM/100APPLE",
            timeout=15,
        )
        if code != 0:
            raise RuntimeError(f"Lỗi khi xoá DCIM: {err or out}")
        print(f"[{udid[:8]}] Đã xoá sạch toàn bộ ảnh/video trong Album.")
    finally:
        ssh.close()
        forwarder.stop()


def select_target_devices() -> list[dict]:
    """Hiển thị danh sách iPhone cắm USB và cho phép chọn 1, nhiều hoặc tất cả máy."""
    devices = get_usbmux_usb_devices()
    if not devices:
        raise RuntimeError("Không tìm thấy iPhone nào đang cắm cáp USB.")

    print("\n=== DANH SÁCH IPHONE ĐANG KẾT NỐI USB ===")
    for idx, dev in enumerate(devices, start=1):
        name_part = f" | Tên: {dev['name']}" if dev["name"] else ""
        slot_part = f" | Slot config: #{dev['config_slot']}" if dev["config_slot"] else ""
        print(f"  [{idx}] UDID: {dev['udid']}{name_part}{slot_part}")

    while True:
        raw = input(
            "\nChọn máy (VD: 1 | 1,2 | all | Enter = chọn máy [1]): "
        ).strip().lower()

        if raw == "":
            return [devices[0]]
        if raw == "all":
            return devices

        try:
            indices = [int(x.strip()) for x in raw.split(",") if x.strip()]
            if not indices or any(i < 1 or i > len(devices) for i in indices):
                raise ValueError
            # Giữ thứ tự và loại bỏ số trùng lặp
            unique_indices = list(dict.fromkeys(indices))
            return [devices[i - 1] for i in unique_indices]
        except ValueError:
            print(f"Nhập không hợp lệ. Vui lòng nhập số từ 1 đến {len(devices)} hoặc 'all'.")


if __name__ == "__main__":
    selected_devices = select_target_devices()

    action = input(
        "\nChọn thao tác ([1] Gửi video vào Album (mặc định) | [2] Xoá sạch Album | [3] Cài mediaimport): "
    ).strip()

    if action == "2":
        for dev in selected_devices:
            clear_camera_roll(udid=dev["udid"])
    elif action == "3":
        default_bin = Path(__file__).with_name("mediaimport")
        raw = input(f"\nĐường dẫn file mediaimport (Enter = {default_bin}): ").strip().strip('"')
        for dev in selected_devices:
            install_mediaimport(dev["udid"], raw or str(default_bin))
    else:
        video_input = input(
            f"\nĐường dẫn video (Enter = {DEFAULT_VIDEO_PATH}): "
        ).strip().strip('"')
        video_path = video_input or DEFAULT_VIDEO_PATH

        for dev in selected_devices:
            send_video_to_camera_roll(
                local_video_path=video_path,
                udid=dev["udid"],
            )