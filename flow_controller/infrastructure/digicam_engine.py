"""Direct in-process digiCamControl camera engine using Python.NET.

All manager and camera access is restricted to one caller-owned STA worker.
Python.NET and the assemblies are loaded only when :meth:`DccEngine.open` runs.
"""

from __future__ import annotations

from datetime import datetime
import ctypes
import hashlib
import inspect
import json
import os
from pathlib import Path, PureWindowsPath
import queue
import re
import struct
import sys
import threading
import time
from typing import Any, Callable


_PROPERTY_SKIP = {
    "AdvancedProperties",
    "BatteryLevel",
    "Capabilities",
    "DeviceName",
    "DisplayName",
    "IsBusy",
    "IsConnected",
    "PortName",
    "Properties",
    "SerialNumber",
}


def _value(obj: object, *names: str, default: Any = None) -> Any:
    for name in names:
        try:
            return getattr(obj, name)
        except Exception:
            continue
    return default


def _items(value: object | None) -> list[Any]:
    if value is None:
        return []
    try:
        return list(value)
    except (TypeError, RuntimeError):
        return []


def _label(name: str) -> str:
    text = re.sub(r"(?<!^)(?=[A-Z])", " ", name).replace("_", " ")
    return text.strip().title()


def _same_object(left: object, right: object) -> bool:
    if left is right:
        return True
    try:
        return bool(left == right)
    except Exception:
        return False


class DccEngine:
    """Synchronous facade over a dedicated STA digiCamControl worker."""

    def __init__(
        self,
        runtime_dir: str | os.PathLike[str] | None = None,
        output_dir: str | os.PathLike[str] | None = None,
        *,
        manager_factory: Callable[..., object] | None = None,
    ) -> None:
        configured_runtime = runtime_dir or os.environ.get("FLOW_CONTROLLER_CAMERA_RUNTIME")
        self.runtime_dir = Path(configured_runtime).expanduser() if configured_runtime else (
            Path(__file__).resolve().parents[1] / "camera_runtime"
        )
        default_output = Path.home() / "Pictures" / "Flow Controller Captures"
        self.output_dir = Path(output_dir).expanduser() if output_dir else default_output
        self._manager_factory = manager_factory
        self._manager: object | None = None
        self._capability_enum: object | None = None
        self._capability_enum_values: list[object] | None = None
        self._capability_enum_by_name: dict[str, object] | None = None
        self._dispatcher: object | None = None
        self._dispatcher_type: object | None = None
        self._dispatcher_frame_type: object | None = None
        self._dispatcher_priority: object | None = None
        self._action_type: object | None = None
        self._dll_directory_handle: object | None = None
        self._canon_directory_handle: object | None = None
        self._native_libraries: list[object] = []
        self._canon_sdk_ready = False
        self._subscriptions: list[tuple[object, object]] = []
        self._device_subscriptions: list[tuple[object, object]] = []
        self._delegates: list[object] = []
        self._pending_captures: queue.SimpleQueue[object] = queue.SimpleQueue()
        self._pending_events: queue.SimpleQueue[tuple[str, object | None]] = queue.SimpleQueue()
        self._owner_ident: int | None = None
        self._bulb_device: object | None = None
        # The driver exposes MovieIsRecording only on transient live-view
        # frames. Track commands acknowledged for the selected stable ID.
        self._recording_camera_id: str | None = None
        self._capture_started: float | None = None
        self._capture_device: object | None = None
        # When the last shot was asked for. Unlike _capture_started this is
        # kept after the shot ends, to time a photo that arrives late.
        self._capture_requested: float | None = None
        self._keep_alive_state: dict[str, tuple[float, float, str]] = {}

    def _call(self, function: Callable[[], Any], *, bind: bool = False) -> Any:
        current = threading.get_ident()
        if self._owner_ident is None:
            if not bind:
                raise RuntimeError("Camera engine is not open")
            self._owner_ident = current
        elif current != self._owner_ident:
            raise RuntimeError("All camera engine calls must use its owning STA thread")
        return function()

    def open(self) -> dict[str, Any]:
        return self._call(self._open, bind=True)

    def scan(self) -> dict[str, Any]:
        return self._call(self._scan)

    def select(self, camera_id: str) -> dict[str, Any]:
        return self._call(lambda: self._select(str(camera_id)))

    def snapshot(self) -> dict[str, Any]:
        return self._call(self._snapshot)

    def is_busy(self) -> bool:
        return self._call(self._is_busy)

    def capture_preserves_live_view(self) -> bool:
        return self._call(lambda: self._capture_preserves_live_view(self._selected()))

    def execute(self, action: str, params: dict[str, Any] | None = None) -> Any:
        safe_params = dict(params or {})
        return self._call(lambda: self._execute(str(action), safe_params))

    def frame(self) -> bytes | None:
        return self._call(self._frame)

    def poll_events(self) -> list[dict[str, Any]]:
        return self._call(self._poll_events)

    def pump(self) -> None:
        self._call(self._pump)

    def close(self) -> None:
        if self._owner_ident is None:
            return
        self._call(self._close)

    def _open(self) -> dict[str, Any]:
        if self._manager is not None:
            return self._snapshot()
        if self._manager_factory is not None:
            try:
                inspect.signature(self._manager_factory).bind(self.runtime_dir)
            except TypeError:
                self._manager = self._manager_factory()
            else:
                self._manager = self._manager_factory(self.runtime_dir)
        else:
            try:
                self._manager = self._load_manager()
            except Exception:
                self._cleanup_runtime()
                raise
        if self._manager is None:
            raise RuntimeError("digiCamControl DeviceManager could not be created")
        try:
            self._subscribe_events()
            return self._scan()
        except Exception:
            try:
                self._close()
            except Exception:
                self._manager = None
            raise

    def _load_manager(self) -> object:
        runtime = self.runtime_dir.resolve()
        device_dll = runtime / "CameraControl.Devices.dll"
        if not device_dll.is_file():
            raise RuntimeError(
                "digiCamControl runtime is missing CameraControl.Devices.dll at "
                f"{device_dll}. Install or repair the bundled camera runtime."
            )
        if sys.platform == "win32":
            self._unblock_verified_runtime(runtime)
        try:
            import pythonnet

            pythonnet.load("netfx")
            import clr
        except Exception as exc:
            raise RuntimeError(
                "Direct camera support requires Python.NET with the .NET Framework runtime: "
                f"{exc}"
            ) from exc

        runtime_text = str(runtime)
        if runtime_text not in sys.path:
            sys.path.insert(0, runtime_text)
        if sys.platform == "win32":
            self._prepare_native_runtime(runtime)
        try:
            clr.AddReference(str(device_dll))
            try:
                clr.AddReference("WindowsBase")
            except Exception:
                framework = "Framework64" if sys.maxsize > 2**32 else "Framework"
                windows_base = (
                    Path(os.environ.get("WINDIR", r"C:\Windows"))
                    / "Microsoft.NET"
                    / framework
                    / "v4.0.30319"
                    / "WPF"
                    / "WindowsBase.dll"
                )
                if not windows_base.is_file():
                    raise
                clr.AddReference(str(windows_base))
            from CameraControl.Devices import CameraDeviceManager
            from CameraControl.Devices.Classes import CapabilityEnum
            from System import Action
            from System.Windows.Threading import Dispatcher, DispatcherFrame, DispatcherPriority
        except Exception as exc:
            raise RuntimeError(
                f"Could not load the bundled digiCamControl library {device_dll}: {exc}"
            ) from exc

        self._capability_enum = CapabilityEnum
        self._dispatcher = Dispatcher.CurrentDispatcher
        self._dispatcher_type = Dispatcher
        self._dispatcher_frame_type = DispatcherFrame
        self._dispatcher_priority = DispatcherPriority
        self._action_type = Action
        try:
            manager = CameraDeviceManager(str(runtime / "DeviceData"))
            manager.UseExperimentalDrivers = self._canon_sdk_ready
            return manager
        except Exception as exc:
            raise RuntimeError(f"Could not initialise digiCamControl DeviceManager: {exc}") from exc

    @staticmethod
    def _unblock_verified_runtime(runtime: Path) -> None:
        """Remove Windows Mark of the Web from manifest-verified bundled DLLs.

        When an application ZIP downloaded from GitHub is extracted and launched
        with an existing Python environment (skipping install.bat), Windows leaves
        a Zone.Identifier alternate data stream on every DLL and .NET Framework
        refuses to load the managed assemblies. Verify each blocked DLL against
        runtime-lock.json before clearing its Zone.Identifier stream.
        """
        manifest_path = runtime / "runtime-lock.json"
        if not manifest_path.is_file():
            return
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(
                f"Could not read camera runtime manifest {manifest_path}: {exc}"
            ) from exc
        entries = manifest.get("runtime")
        if not isinstance(entries, dict):
            return

        blocked: list[tuple[str, Path, str, str]] = []
        for name, entry in entries.items():
            if not isinstance(name, str) or not name.lower().endswith(".dll"):
                continue
            if not isinstance(entry, dict) or not isinstance(entry.get("sha256"), str):
                continue
            path = (runtime / name).resolve()
            if not path.is_relative_to(runtime):
                raise RuntimeError(f"Invalid camera library path in manifest: {name}")
            if not path.is_file():
                continue
            ads = f"{path}:Zone.Identifier"
            if os.path.exists(ads):
                blocked.append((name, path, ads, entry["sha256"]))

        for name, path, _ads, expected_sha256 in blocked:
            actual_sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
            if actual_sha256.lower() != expected_sha256.lower():
                raise RuntimeError(
                    f"Camera library failed verification before unblocking: {name}. "
                    "Extract a fresh application ZIP or run install.bat."
                )

        for name, _path, ads, _expected_sha256 in blocked:
            try:
                os.remove(ads)
            except FileNotFoundError:
                pass
            except OSError as exc:
                raise RuntimeError(
                    f"Could not unblock downloaded camera library {name}: {exc}. "
                    "Unblock the downloaded ZIP or run install.bat."
                ) from exc

    @staticmethod
    def _pe_architecture(path: Path) -> str | None:
        names = {0x14C: "32-bit", 0x8664: "64-bit", 0xAA64: "ARM64"}
        try:
            with path.open("rb") as stream:
                stream.seek(0x3C)
                pe_offset = struct.unpack("<I", stream.read(4))[0]
                stream.seek(pe_offset + 4)
                machine = struct.unpack("<H", stream.read(2))[0]
            return names.get(machine, f"machine 0x{machine:04x}")
        except (OSError, struct.error):
            return None

    @staticmethod
    def _file_version(path: Path) -> str:
        from ctypes import wintypes

        version = ctypes.WinDLL("version", use_last_error=True)
        version.GetFileVersionInfoSizeW.argtypes = [
            wintypes.LPCWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        version.GetFileVersionInfoSizeW.restype = wintypes.DWORD
        version.GetFileVersionInfoW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
        ]
        version.GetFileVersionInfoW.restype = wintypes.BOOL
        version.VerQueryValueW.argtypes = [
            ctypes.c_void_p,
            wintypes.LPCWSTR,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(wintypes.UINT),
        ]
        version.VerQueryValueW.restype = wintypes.BOOL
        size = version.GetFileVersionInfoSizeW(str(path), None)
        if not size:
            raise OSError(f"No Windows version metadata in {path.name}")
        buffer = ctypes.create_string_buffer(size)
        if not version.GetFileVersionInfoW(str(path), 0, size, buffer):
            raise ctypes.WinError(ctypes.get_last_error())
        pointer, length = ctypes.c_void_p(), wintypes.UINT()
        if not version.VerQueryValueW(
            buffer, "\\", ctypes.byref(pointer), ctypes.byref(length)
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        values = ctypes.cast(pointer, ctypes.POINTER(wintypes.DWORD))
        return ".".join(
            str(part)
            for part in (
                values[2] >> 16,
                values[2] & 0xFFFF,
                values[3] >> 16,
                values[3] & 0xFFFF,
            )
        )

    def _prepare_native_runtime(self, runtime: Path) -> None:
        from .canon_sdk import installed_sdk_directory, validate_sdk

        self._canon_sdk_ready = False
        self._dll_directory_handle = os.add_dll_directory(str(runtime))
        bundled_canon = runtime / "canon"
        has_bundle = bundled_canon.exists() or bundled_canon.is_symlink()
        try:
            # A per-user installation survives application ZIP upgrades and
            # keeps licensed vendor files outside the published app package.
            if has_bundle:
                sdk_directory = bundled_canon
                validate_sdk(sdk_directory, verify_manifest=True)
            else:
                installed = installed_sdk_directory()
                if installed is not None:
                    sdk_directory = installed
                else:
                    sdk_directory = runtime
                    validate_sdk(sdk_directory)
            if sdk_directory.resolve() != runtime.resolve():
                self._canon_directory_handle = os.add_dll_directory(str(sdk_directory))
            for name in ("EdsImage.dll", "EDSDK.dll"):
                self._native_libraries.append(ctypes.WinDLL(str(sdk_directory / name)))
            self._canon_sdk_ready = True
        except Exception as exc:
            repair = (
                "Extract a fresh Canon-enabled application ZIP to repair the bundled SDK. "
                if has_bundle else
                "Run setup_canon.bat to import your official Windows Canon SDK. "
            )
            self._pending_events.put((
                "error",
                f"Canon camera support is unavailable: {exc}. "
                + repair + "Nikon, WIA, and other digiCamControl drivers remain available.",
            ))

    def _require_manager(self) -> object:
        if self._manager is None:
            raise RuntimeError("Camera engine is not open")
        return self._manager

    def _scan(self) -> dict[str, Any]:
        manager = self._require_manager()
        method = _value(manager, "ConnectToCamera")
        if callable(method):
            method()
        self._refresh_device_subscriptions()
        return self._snapshot()

    def _devices(self) -> list[object]:
        manager = self._require_manager()
        return [
            device
            for device in _items(_value(manager, "ConnectedDevices", default=[]))
            if bool(_value(device, "IsConnected", default=False))
        ]

    @staticmethod
    def _camera_id(device: object) -> str | None:
        for name in ("SerialNumber", "PortName"):
            raw = _value(device, name)
            if raw is not None and str(raw).strip():
                return str(raw).strip()
        return None

    @staticmethod
    def _camera_name(device: object, camera_id: str) -> str:
        raw = _value(device, "DisplayName", "DeviceName", "Name")
        return str(raw).strip() if raw is not None and str(raw).strip() else camera_id

    def _selected(self, *, required: bool = False) -> object | None:
        manager = self._require_manager()
        selected = _value(manager, "SelectedCameraDevice")
        if required and selected is not None and not bool(
            _value(selected, "IsConnected", default=False)
        ):
            raise RuntimeError("The selected camera is not connected")
        connected = self._devices()
        if selected is not None and not any(
            candidate is selected
            or (
                self._camera_id(candidate) is not None
                and self._camera_id(candidate) == self._camera_id(selected)
            )
            for candidate in connected
        ):
            selected = None
        if required:
            if selected is None:
                raise RuntimeError("No camera is selected")
        return selected

    def _select(self, camera_id: str) -> dict[str, Any]:
        if self._bulb_device is not None:
            raise RuntimeError("Stop the active bulb exposure before selecting another camera")
        manager = self._require_manager()
        previous = self._selected()
        previous_id = self._camera_id(previous) if previous is not None else None
        match = next((d for d in self._devices() if self._camera_id(d) == camera_id), None)
        if match is None:
            raise ValueError(f"Camera {camera_id!r} is not connected")
        try:
            manager.SelectedCameraDevice = match
        except Exception as exc:
            raise RuntimeError(f"Could not select camera {camera_id!r}: {exc}") from exc
        self._refresh_device_subscriptions()
        if previous_id != camera_id:
            self._recording_camera_id = None
        return self._snapshot()

    def _is_busy(self) -> bool:
        selected = self._selected()
        if selected is None or self._camera_id(selected) is None:
            return False
        return bool(_value(selected, "IsBusy", default=False))

    def _get_capability_enum_values(self) -> list[object]:
        enum_type = self._capability_enum
        if enum_type is None:
            return []
        values = self._capability_enum_values
        if values is None:
            try:
                from System import Enum

                values = list(Enum.GetValues(enum_type))
            except Exception:
                try:
                    values = list(enum_type)
                except Exception:
                    values = []
            self._capability_enum_values = values
            self._capability_enum_by_name = {
                str(_value(member, "name", default=member)).casefold(): member
                for member in values
            }
        return values

    def _capability_names(self, device: object) -> list[str]:
        explicit = _value(device, "capabilities", "Capabilities")
        if explicit is not None:
            return sorted({str(item) for item in _items(explicit)})
        checker = _value(device, "GetCapability")
        if self._capability_enum is None or not callable(checker):
            return []
        values = self._get_capability_enum_values()
        supported: list[str] = []
        for member in values:
            try:
                if checker(member):
                    supported.append(str(_value(member, "name", default=member)))
            except Exception:
                continue
        return sorted(set(supported))

    def _properties(self, device: object) -> tuple[list[dict[str, Any]], dict[str, object]]:
        result: list[dict[str, Any]] = []
        objects: dict[str, object] = {}
        seen: list[object] = []
        for name in dir(device):
            if name.startswith("_") or name in _PROPERTY_SKIP:
                continue
            try:
                prop = getattr(device, name)
            except Exception:
                continue
            if not hasattr(prop, "Value") or not hasattr(prop, "Values"):
                continue
            stable = re.sub(r"[^a-z0-9]+", "_", name.casefold()).strip("_")
            self._append_property(result, objects, stable, _label(name), prop)
            seen.append(prop)

        for index, prop in enumerate(_items(_value(device, "Properties"))):
            if not hasattr(prop, "Value") or not hasattr(prop, "Values"):
                continue
            if any(_same_object(prop, previous) for previous in seen):
                continue
            raw_name = _value(prop, "Name", default=f"property_{index}")
            base = re.sub(r"[^a-z0-9]+", "_", str(raw_name).casefold()).strip("_")
            stable = self._unique_property_key(base, objects, prop, index)
            self._append_property(result, objects, stable, str(raw_name), prop)
            seen.append(prop)

        advanced = _value(device, "AdvancedProperties")
        for index, entry in enumerate(_items(advanced)):
            prop = entry
            if not hasattr(prop, "Value") or not hasattr(prop, "Values"):
                continue
            if any(_same_object(prop, previous) for previous in seen):
                continue
            raw_name = _value(entry, "Name", "Key", default=f"property_{index}")
            base = "advanced." + re.sub(
                r"[^a-z0-9]+", "_", str(raw_name).casefold()
            ).strip("_")
            stable = self._unique_property_key(base, objects, prop, index)
            display = str(_value(entry, "Label", "Name", default=raw_name))
            self._append_property(result, objects, stable, display, prop)
            seen.append(prop)
        result.sort(key=lambda item: item["name"].casefold())
        return result, objects

    @staticmethod
    def _unique_property_key(
        base: str,
        objects: dict[str, object],
        prop: object,
        index: int,
    ) -> str:
        if base not in objects:
            return base
        raw_code = _value(prop, "Code")
        suffix = str(raw_code) if raw_code not in (None, "", 0, "0") else str(index + 1)
        candidate = f"{base}.{suffix}"
        discriminator = 2
        while candidate in objects:
            candidate = f"{base}.{suffix}.{discriminator}"
            discriminator += 1
        return candidate

    @staticmethod
    def _append_property(
        result: list[dict[str, Any]],
        objects: dict[str, object],
        name: str,
        label: str,
        prop: object,
    ) -> None:
        values = [str(item) for item in _items(_value(prop, "Values", default=[]))]
        current = _value(prop, "Value")
        readonly = bool(_value(prop, "IsReadOnly", "Readonly", default=False))
        enabled = _value(prop, "IsEnabled", default=True)
        available = _value(prop, "Available", default=True)
        readonly = readonly or not bool(enabled) or not bool(available) or not values
        result.append(
            {
                "name": name,
                "label": label,
                "value": "" if current is None else str(current),
                "values": values,
                "readonly": readonly,
            }
        )
        objects[name] = prop

    def _snapshot(self) -> dict[str, Any]:
        cameras = []
        for device in self._devices():
            camera_id = self._camera_id(device)
            if camera_id is not None:
                cameras.append({"id": camera_id, "name": self._camera_name(device, camera_id)})
        selected = self._selected()
        selected_id = self._camera_id(selected) if selected is not None else None
        capabilities: list[str] = []
        properties: list[dict[str, Any]] = []
        battery: int | None = None
        busy = False
        capture_in_ram = False
        if selected is not None and selected_id is not None:
            capabilities = self._capability_names(selected)
            properties, _ = self._properties(selected)
            raw_battery = _value(selected, "Battery")
            try:
                parsed_battery = int(str(raw_battery).rstrip("%"))
                battery = parsed_battery if parsed_battery >= 0 else None
            except (TypeError, ValueError):
                battery = None
            busy = bool(_value(selected, "IsBusy", default=False))
            capture_in_ram = bool(_value(selected, "CaptureInSdRam", default=False))
        return {
            "cameras": cameras,
            "selected": selected_id,
            "capabilities": capabilities,
            "properties": properties,
            "battery": battery,
            "busy": busy,
            "recording": (selected_id is not None
                          and self._recording_camera_id == selected_id),
            "bulb_active": (selected_id is not None
                            and self._camera_id(self._bulb_device) == selected_id),
            "capture_in_ram": capture_in_ram,
            "capture_preserves_live_view": self._capture_preserves_live_view(selected),
        }

    @staticmethod
    def _canon_camera(device: object) -> object | None:
        if "canon" in str(_value(device, "Manufacturer", default="")).casefold():
            # Camera is a field of the Canon driver class, not an ICameraDevice
            # member, so the interface proxies Python.NET hands out hide it.
            return _value(_value(device, "__implementation__", default=device), "Camera")
        return None

    @classmethod
    def _capture_preserves_live_view(cls, device: object) -> bool:
        camera = cls._canon_camera(device)
        if camera is None:
            return False
        quality = _value(camera, "ImageQuality")
        # Upstream rejects RAW+JPEG in its live-view capture path.
        return str(_value(quality, "SecondaryImageFormat", default="")) == "Unknown"

    @classmethod
    def _set_capture_target(cls, device: object, requested: bool) -> None:
        camera = cls._canon_camera(device)
        expected = 2 if requested else 1  # Canon SaveTo.Host / Camera
        if camera is not None:
            # Avoid resetting SaveTo/capacity before every shot as the desktop
            # sets these on connection or when the destination changes.
            actual = int(camera.GetProperty(0x0000000B))
            if actual == expected and bool(device.CaptureInSdRam) == requested:
                return
        device.CaptureInSdRam = requested
        if camera is not None:
            # Verify native SaveTo, not the driver's cached checkbox value.
            actual = int(camera.GetProperty(0x0000000B))
            if actual != expected:
                raise RuntimeError(
                    f"Canon did not accept the capture destination: requested "
                    f"{'computer' if requested else 'camera card'}, SaveTo={actual}. "
                    "Reconnect the camera and select the destination again."
                )

    def _require_capability(self, device: object, action: str, aliases: tuple[str, ...]) -> None:
        explicit = _value(device, "capabilities", "Capabilities")
        if explicit is None:
            checker = _value(device, "GetCapability")
            if self._capability_enum is not None and callable(checker):
                self._get_capability_enum_values()
                by_name = self._capability_enum_by_name or {}
                for alias in aliases:
                    member = by_name.get(alias.casefold())
                    if member is not None:
                        try:
                            if checker(member):
                                return
                        except Exception:
                            continue
                raise RuntimeError(f"The selected camera does not support {action}")
        available = {name.casefold() for name in self._capability_names(device)}
        if not any(alias.casefold() in available for alias in aliases):
            raise RuntimeError(f"The selected camera does not support {action}")

    @classmethod
    def _invoke(cls, device: object, action: str, names: tuple[str, ...], *args: Any) -> Any:
        method = _value(device, *names)
        if not callable(method):
            raise RuntimeError(f"The selected camera does not expose {action}")
        try:
            return method(*args)
        except Exception as exc:
            camera = cls._canon_camera(device)
            if camera is None or action not in {"capture", "capture_no_af"}:
                raise
            # Upstream can throw before shutter release. Never retry the shot:
            # a file-created event may already be queued for this request.
            cleanup_error = ""
            try:
                camera.ResetShutterButton()
            except Exception as release_exc:
                cleanup_error = f" Shutter release also failed: {release_exc}"
            target = "computer" if bool(_value(device, "CaptureInSdRam")) else "camera card"
            code = _value(exc, "EosErrorCode", "ErrorCode", default="unknown")
            message = _value(exc, "Message", default=str(exc))
            raise RuntimeError(
                f"Canon capture failed (destination: {target}; code: {code}; command: {names[0]}). "
                f"{message}{cleanup_error}"
            ) from exc

    _SIMPLE_ACTIONS: dict[str, tuple[str, str]] = {
        "live_start": ("LiveView", "StartLiveView"),
        "live_stop": ("LiveView", "StopLiveView"),
        "autofocus": ("LiveView", "AutoFocus"),
        "camera_lock": ("CanLockFocus", "LockCamera"),
        "camera_unlock": ("CanLockFocus", "UnLockCamera"),
    }

    def _execute_set_output(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        raw_path = str(params.get("path", "")).strip()
        if not raw_path or "://" in raw_path:
            raise ValueError("set_output requires a local directory path")
        destination = Path(raw_path).expanduser().resolve()
        destination.mkdir(parents=True, exist_ok=True)
        if not destination.is_dir():
            raise ValueError(f"Camera output path is not a directory: {destination}")
        self.output_dir = destination
        return {"ok": True, "action": action, "output_dir": str(destination)}

    def _execute_capture(self, device: object, action: str, params: dict[str, Any]) -> None:
        if "capture_in_ram" in params:
            self._require_capability(device, "capture in RAM", ("CaptureInRam",))
            if not hasattr(device, "CaptureInSdRam"):
                raise RuntimeError("The selected camera does not expose capture-in-RAM control")
            if bool(_value(device, "IsBusy", default=False)):
                raise RuntimeError("The selected camera is busy with another capture")
            requested = bool(params["capture_in_ram"])
            if self._canon_camera(device) is None or requested != bool(device.CaptureInSdRam):
                self._set_capture_target(device, requested)
        if action == "capture_no_af":
            self._require_capability(device, action, ("CaptureNoAf",))
        if bool(_value(device, "IsBusy", default=False)):
            raise RuntimeError("The selected camera is busy with another capture")
        canon = self._canon_camera(device)
        # The native Canon driver owns IsBusy, just as in CameraHelper.
        if canon is None:
            try:
                device.IsBusy = True
            except Exception:
                pass
        self._capture_started = self._capture_requested = time.monotonic()
        self._capture_device = device
        try:
            live_capture = canon is not None and bool(params.get("live_view_capture"))
            if live_capture and action == "capture" and params.get("autofocus_before_capture", False):
                self._invoke(device, "autofocus", ("AutoFocus",))
            method = "CapturePhotoNoAf" if live_capture or action == "capture_no_af" else "CapturePhoto"
            self._invoke(device, action, (method,))
        except Exception:
            self._capture_started = None
            self._capture_device = None
            try:
                device.IsBusy = False
            except Exception:
                pass
            raise

    def _execute_zoom(self, device: object, action: str, params: dict[str, Any]) -> dict[str, Any]:
        self._require_capability(device, action, ("Zoom",))
        prop = _value(device, "LiveViewImageZoomRatio")
        if prop is None:
            raise RuntimeError("The selected camera does not expose live-view zoom")
        requested = str(params["value"])
        if hasattr(prop, "Values"):
            values = [str(item) for item in _items(prop.Values)]
            if requested not in values:
                raise ValueError(f"Invalid zoom value {requested!r}; choose one of {values}")
            self._set_property_value(prop, requested)
            if bool(_value(prop, "HaveError", default=False)):
                raise RuntimeError(
                    f"Camera rejected zoom value {requested!r}; current value is {prop.Value!r}"
                )
        else:
            device.LiveViewImageZoomRatio = params["value"]
        return {"ok": True, "action": action, "snapshot": self._snapshot()}

    def _execute_set_property(self, device: object, action: str, params: dict[str, Any]) -> dict[str, Any]:
        name = str(params.get("name", ""))
        requested = str(params.get("value", ""))
        _properties, objects = self._properties(device)
        prop = objects.get(name)
        if prop is None:
            raise ValueError(f"Unknown camera property {name!r}")
        readonly = bool(_value(prop, "IsReadOnly", "Readonly", default=False)) or not bool(
            _value(prop, "IsEnabled", default=True)
        )
        if readonly:
            raise ValueError(f"Camera property {name!r} is read-only")
        values = [str(item) for item in _items(_value(prop, "Values", default=[]))]
        if requested not in values:
            raise ValueError(f"Invalid value {requested!r} for {name}; choose one of {values}")
        self._set_property_value(prop, requested)
        if bool(_value(prop, "HaveError", default=False)):
            raise RuntimeError(
                f"Camera rejected {name}={requested!r}; current value is {prop.Value!r}"
            )
        return {"ok": True, "action": action, "property": name,
                "value": str(prop.Value), "snapshot": self._snapshot()}

    def _execute(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        action = action.strip().casefold()
        if action == "set_output":
            return self._execute_set_output(action, params)

        device = self._selected(required=True)
        assert device is not None
        if self._bulb_device is not None and action != "bulb_stop":
            raise RuntimeError("The selected camera is busy with a bulb exposure")
        if action == "capture_target":
            requested = params.get("capture_in_ram")
            if not isinstance(requested, bool):
                raise ValueError("capture_target requires a capture_in_ram boolean")
            self._require_capability(device, "capture in RAM", ("CaptureInRam",))
            self._set_capture_target(device, requested)
            return {"ok": True, "action": action, "snapshot": self._snapshot()}
        if action in {"capture", "capture_no_af"}:
            self._execute_capture(device, action, params)
        elif action in self._SIMPLE_ACTIONS:
            cap, method = self._SIMPLE_ACTIONS[action]
            self._require_capability(device, action, (cap,))
            self._invoke(device, action, (method,))
        elif action == "focus":
            self._require_capability(device, action, ("SimpleManualFocus",))
            self._invoke(device, action, ("Focus",), int(params["step"]))
        elif action == "focus_point":
            self._require_capability(device, action, ("LiveView",))
            self._invoke(device, action, ("Focus",), int(params["x"]), int(params["y"]))
        elif action == "video_start":
            self._require_capability(device, action, ("RecordMovie",))
            self._invoke(device, action, ("StartRecordMovie",))
            self._run_queued_recording_start(device)
            self._recording_camera_id = self._camera_id(device)
        elif action == "video_stop":
            self._require_capability(device, action, ("RecordMovie",))
            self._invoke(device, action, ("StopRecordMovie",))
            self._recording_camera_id = None
        elif action == "bulb_start":
            self._require_capability(device, action, ("Bulb",))
            if bool(_value(device, "IsBusy", default=False)):
                raise RuntimeError("The selected camera is busy")
            self._invoke(device, action, ("StartBulbMode",))
            device.IsBusy = True
            self._bulb_device = device
        elif action == "bulb_stop":
            self._require_capability(device, action, ("Bulb",))
            bulb_device = self._bulb_device or device
            self._invoke(bulb_device, action, ("EndBulbMode",))
            bulb_device.IsBusy = False
            self._bulb_device = None
            device.IsBusy = False
        elif action == "zoom":
            return self._execute_zoom(device, action, params)
        elif action == "set_property":
            return self._execute_set_property(device, action, params)
        else:
            raise ValueError(f"Unknown camera action {action!r}")
        return {"ok": True, "action": action}

    def _run_queued_recording_start(self, device: object) -> None:
        # Canon's StartRecordMovie only queues the start, and the queue runs
        # one action per live-view frame read. Run it now, or drop it: left
        # queued it would start a recording, unasked and unreported, whenever
        # live view next delivers a frame.
        pending = _value(self._canon_camera(device), "LiveViewqueue")
        if pending is None:
            return
        try:
            waiting = int(pending.Count)
            while waiting:
                self._invoke(device, "live view", ("GetLiveViewImage",))
                remaining = int(pending.Count)
                if remaining >= waiting:
                    raise RuntimeError(
                        "Video did not start: the camera starts a recording only "
                        "while live view is delivering frames. Start live view, "
                        "then start the video."
                    )
                waiting = remaining
        except Exception:
            pending.Clear()
            raise

    @staticmethod
    def _set_property_value(prop: object, requested: str) -> None:
        # Keep native camera writes on the owning STA worker. Upstream's Value
        # setter otherwise starts a second thread and returns before completion.
        setter = _value(prop, "SetValueSynchronously")
        if callable(setter):
            setter(requested)
        else:
            prop.Value = requested

    def _frame(self) -> bytes | None:
        device = self._selected(required=True)
        assert device is not None
        self._require_capability(device, "live view", ("LiveView",))
        data = self._invoke(device, "live view", ("GetLiveViewImage",))
        image = _value(data, "ImageData", "Data", default=data)
        if image is None:
            return None
        try:
            position = int(_value(data, "ImageDataPosition", default=0) or 0)
        except (TypeError, ValueError):
            position = 0
        payload = self._copy_frame_bytes(image, position)
        return payload if payload.startswith(b"\xff\xd8") else None

    @staticmethod
    def _copy_frame_bytes(image: object, position: int) -> bytes:
        # Avoid Python.NET per-byte iteration over System.Byte[] at 30 FPS by
        # pinning the managed array once and copying in C when available.
        if not isinstance(image, (bytes, bytearray, memoryview)) and hasattr(image, "Length"):
            try:
                length = int(image.Length)
                start = position if 0 < position < length else 0
                if length <= 0:
                    return b""
                from System.Runtime.InteropServices import GCHandle, GCHandleType

                handle = GCHandle.Alloc(image, GCHandleType.Pinned)
                try:
                    ptr = handle.AddrOfPinnedObject().ToInt64()
                    return ctypes.string_at(ptr + start, length - start)
                finally:
                    handle.Free()
            except Exception:
                pass
        payload = bytes(image)
        if 0 < position < len(payload):
            payload = payload[position:]
        return payload

    def _subscribe_events(self) -> None:
        manager = self._require_manager()

        def captured(*args: object) -> None:
            self._pending_captures.put((args[-1] if args else None, time.monotonic()))

        def connected(*_args: object) -> None:
            self._pending_events.put(("connection", None))

        def disconnected(*_args: object) -> None:
            self._pending_events.put(("connection", None))

        for event_name, handler, required in (
            ("PhotoCaptured", captured, True),
            ("CameraConnected", connected, False),
            ("CameraDisconnected", disconnected, False),
        ):
            event = _value(manager, event_name)
            if event is None:
                if required:
                    raise RuntimeError(
                        "The loaded digiCamControl manager has no PhotoCaptured event"
                    )
                continue
            try:
                event.__iadd__(handler)
            except Exception as exc:
                if required:
                    raise RuntimeError(
                        f"Could not subscribe to digiCamControl PhotoCaptured: {exc}"
                    ) from exc
                continue
            self._subscriptions.append((event, handler))
            self._delegates.append(handler)

    def _unsubscribe_events(self) -> list[str]:
        errors = self._unsubscribe_device_events()
        for event, handler in reversed(self._subscriptions):
            try:
                event.__isub__(handler)
            except Exception as exc:
                errors.append(f"could not unsubscribe manager event: {exc}")
        self._subscriptions.clear()
        self._delegates.clear()
        return errors

    def _unsubscribe_device_events(self) -> list[str]:
        errors: list[str] = []
        for event, handler in reversed(self._device_subscriptions):
            try:
                event.__isub__(handler)
            except Exception as exc:
                errors.append(f"could not unsubscribe camera event: {exc}")
            try:
                self._delegates.remove(handler)
            except ValueError:
                pass
        self._device_subscriptions.clear()
        return errors

    def _refresh_device_subscriptions(self) -> None:
        self._keep_alive_state.clear()
        errors = self._unsubscribe_device_events()
        if errors:
            raise RuntimeError("; ".join(errors))
        for device in self._devices():
            event = _value(device, "CaptureCompleted")
            if event is None:
                continue

            def completed(*_args: object, current: object = device) -> None:
                self._pending_events.put(("capture_completed", current))

            try:
                event.__iadd__(completed)
            except Exception:
                continue
            self._device_subscriptions.append((event, completed))
            self._delegates.append(completed)

    def _capture_destination(self, event: object) -> Path:
        self.output_dir.mkdir(parents=True, exist_ok=True)
        raw_name = _value(event, "FileName", default="")
        supplied = Path(str(raw_name)).name if raw_name else ""
        suffix = Path(supplied).suffix or ".jpg"
        stem = Path(supplied).stem or datetime.now().strftime("capture_%Y%m%d_%H%M%S")
        counter = 0
        while True:
            discriminator = "" if counter == 0 else f"_{counter}"
            candidate = self.output_dir / f"{stem}{discriminator}{suffix}"
            try:
                with candidate.open("xb"):
                    pass
                return candidate
            except FileExistsError:
                counter += 1

    def _transfer_capture(self, event: object) -> dict[str, Any] | None:
        if event is None:
            return None
        device = _value(event, "CameraDevice", default=self._selected())
        handle = _value(event, "Handle")
        if device is None or handle is None:
            raise RuntimeError("PhotoCaptured did not include a camera and file handle")
        destination: Path | None = None
        try:
            destination = self._capture_destination(event)
            self._invoke(device, "file transfer", ("TransferFile",), handle, str(destination))
            if not destination.is_file() or destination.stat().st_size == 0:
                raise RuntimeError("Camera transfer returned without a photo file")
            return {"path": str(destination)}
        except Exception:
            if destination is not None:
                try:
                    if destination.stat().st_size == 0:
                        destination.unlink()
                except OSError:
                    pass
            raise
        finally:
            try:
                release = _value(device, "ReleaseResurce", "ReleaseResource")
                if not callable(release):
                    raise RuntimeError("Camera does not expose ReleaseResurce")
                release(handle)
            finally:
                try:
                    device.IsBusy = False
                except Exception:
                    pass
                if device is self._capture_device or _same_object(device, self._capture_device):
                    self._capture_started = None
                    self._capture_device = None

    def _poll_events(self) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        while True:
            try:
                captured, announced = self._pending_captures.get_nowait()
            except queue.Empty:
                break
            try:
                started = time.monotonic()
                result = self._transfer_capture(captured)
                if result is not None:
                    if self._capture_requested is not None:
                        # How long the camera took to offer the photo, and
                        # how long copying it took: the two places a photo
                        # that arrives late can have been held up.
                        result["announced_s"] = max(0.0, announced - self._capture_requested)
                        result["transfer_s"] = time.monotonic() - started
                        self._capture_requested = None
                    events.append({"type": "captured", **result})
            except Exception as exc:
                events.append(
                    {"type": "error", "message": f"Could not transfer captured photo: {exc}"}
                )
        while True:
            try:
                kind, payload = self._pending_events.get_nowait()
            except queue.Empty:
                break
            if kind == "connection":
                try:
                    self._refresh_device_subscriptions()
                    events.append({"type": "connection", "snapshot": self._snapshot()})
                except Exception as exc:
                    events.append({"type": "error", "message": f"Could not refresh cameras: {exc}"})
            elif kind == "capture_completed":
                device = payload
                if device is self._capture_device or _same_object(device, self._capture_device):
                    self._capture_started = None
                    self._capture_device = None
                try:
                    if device is not None:
                        device.IsBusy = False
                except Exception:
                    pass
                camera_id = self._camera_id(device) if device is not None else None
                events.append({"type": "capture_completed", "camera_id": camera_id})
            elif kind == "error":
                events.append({"type": "error", "message": str(payload)})
        if self._capture_started is not None and time.monotonic() - self._capture_started > 60:
            device = self._capture_device
            self._capture_started = None
            self._capture_device = None
            if device is not None:
                device.IsBusy = False
            events.append({"type": "error", "message":
                "Capture did not complete within 60 seconds. Check focus, exposure and "
                "camera messages; reconnect the camera if it remains unresponsive."})
        return events

    def _keep_cameras_awake(self) -> None:
        # Runs on the same STA owner as capture and frame reads, even with
        # preview off. Native event callbacks only set KeepAliveRequested.
        if self._manager is None:
            return
        now = time.monotonic()
        active = set()
        for device in self._devices():
            # ConnectedDevices contains ICameraDevice proxies in Python.NET.
            # Canon's KeepAlive/KeepAliveRequested are implementation members,
            # so looking them up on the interface silently skips every pulse.
            device = _value(device, "__implementation__", default=device)
            keep_alive = _value(device, "KeepAlive")
            if not callable(keep_alive) or not bool(_value(device, "IsConnected", default=False)):
                continue
            key = self._camera_id(device) or str(id(device))
            active.add(key)
            if bool(_value(device, "IsBusy", default=False)):
                continue
            due, last_attempt, last_error = self._keep_alive_state.get(
                key, (0.0, float("-inf"), ""))
            requested = bool(_value(device, "KeepAliveRequested", default=False))
            if now - last_attempt < 1.0 or (now < due and not requested):
                continue
            try:
                # Keep-awake is the application's connection policy. A driver
                # reset must not silently disable it for the rest of a session.
                if not bool(_value(device, "PreventShutDown", default=True)):
                    device.PreventShutDown = True
                    if not bool(device.PreventShutDown):
                        raise RuntimeError("The camera driver did not enable shutdown prevention")
                keep_alive()
            except Exception as exc:
                message = f"Could not keep {self._camera_name(device, key)} awake: {exc}"
                if message != last_error:
                    self._pending_events.put(("error", message))
                self._keep_alive_state[key] = (now + 5.0, now, message)
            else:
                self._keep_alive_state[key] = (now + 15.0, now, "")
        self._keep_alive_state = {
            key: value for key, value in self._keep_alive_state.items() if key in active
        }

    def _deliver_canon_events(self) -> None:
        # Canon's SDK hands over its events, a finished photo among them,
        # only when the owning thread asks. The dispatcher frame below is
        # not a promise of that on every PC, and a photo then waits in the
        # camera until something else stirs the SDK. Ask outright.
        if not self._canon_sdk_ready or self._manager is None:
            return
        # By file name, not path: the SDK's own folder is often called EDSDK,
        # and EdsImage.dll beside it has no such function.
        get_event = next((getattr(library, "EdsGetEvent", None)
                          for library in self._native_libraries
                          if PureWindowsPath(str(getattr(library, "_name", "")))
                          .name.casefold() == "edsdk.dll"), None)
        if get_event is None:
            return
        if any(self._canon_camera(device) is not None for device in self._devices()):
            get_event()

    def _pump(self) -> None:
        self._keep_cameras_awake()
        self._deliver_canon_events()
        if self._dispatcher is None:
            return
        frame = self._dispatcher_frame_type()

        def stop_frame() -> None:
            frame.Continue = False

        callback = self._action_type(stop_frame)
        self._dispatcher.BeginInvoke(self._dispatcher_priority.Background, callback)
        self._dispatcher_type.PushFrame(frame)

    def _close(self) -> None:
        manager = self._manager
        if manager is None:
            self._cleanup_runtime()
            for pending in (self._pending_captures, self._pending_events):
                while True:
                    try:
                        pending.get_nowait()
                    except queue.Empty:
                        break
            return
        cleanup_errors = self._unsubscribe_events()
        try:
            while True:
                try:
                    captured, _announced = self._pending_captures.get_nowait()
                except queue.Empty:
                    break
                try:
                    self._transfer_capture(captured)
                except Exception as exc:
                    cleanup_errors.append(f"could not finish captured photo: {exc}")
            if self._bulb_device is not None:
                try:
                    self._invoke(
                        self._bulb_device,
                        "stop bulb exposure during shutdown",
                        ("EndBulbMode",),
                    )
                    self._bulb_device.IsBusy = False
                    self._bulb_device = None
                except Exception as exc:
                    cleanup_errors.append(f"could not stop bulb exposure: {exc}")
            dispose = _value(manager, "Dispose")
            try:
                if callable(dispose):
                    dispose()
                else:
                    close_all = _value(manager, "CloseAll")
                    if callable(close_all):
                        close_all()
            except Exception as exc:
                cleanup_errors.append(f"could not dispose camera manager: {exc}")
        finally:
            self._manager = None
            self._capability_enum = None
            self._capability_enum_values = None
            self._capability_enum_by_name = None
            self._dispatcher = None
            self._dispatcher_type = None
            self._dispatcher_frame_type = None
            self._dispatcher_priority = None
            self._action_type = None
            self._bulb_device = None
            self._recording_camera_id = None
            self._cleanup_runtime()
            while True:
                try:
                    self._pending_captures.get_nowait()
                except queue.Empty:
                    break
            while True:
                try:
                    self._pending_events.get_nowait()
                except queue.Empty:
                    break
        if cleanup_errors:
            raise RuntimeError("Camera cleanup failed: " + "; ".join(cleanup_errors))

    def _cleanup_runtime(self) -> None:
        self._keep_alive_state.clear()
        self._capture_started = None
        self._capture_device = None
        self._capture_requested = None
        self._native_libraries.clear()
        self._canon_sdk_ready = False
        if self._canon_directory_handle is not None:
            try:
                self._canon_directory_handle.close()
            except Exception:
                pass
            self._canon_directory_handle = None
        if self._dll_directory_handle is not None:
            try:
                self._dll_directory_handle.close()
            except Exception:
                pass
            self._dll_directory_handle = None


__all__ = ["DccEngine"]
