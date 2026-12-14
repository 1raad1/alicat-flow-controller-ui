"""Pinned wormhole.bar helper, not Magic Wormhole. No instrument access."""

import hashlib
import os
from pathlib import Path
import platform
import re
import subprocess
import tempfile
import time
import urllib.request
import zipfile

from .quick_tunnel import HostError, file_digest, helper_environment


VERSION = "0.2.1"
# Names the Wormhole relay never grants (edge/src/tunnel.ts at v0.2.1).
RESERVED_NAMES = frozenset(("www", "api", "relay", "admin", "mail", "app", "dashboard"))
SIGN_IN_NEEDED = ("A fixed tunnel name needs a one-time GitHub sign-in to Wormhole on this PC. "
                  "Click 'Sign in with GitHub', then start the relay again.")
# What the relay answers when it refuses a name, and the fixed text shown for it.
# The second field is True when waiting can clear it.
_REFUSALS = (
    ("is already in use", True, ""),
    ("is reserved by another user", False,
     "That fixed tunnel name belongs to another Wormhole account. Choose a different name."),
    ("is reserved", False, "That fixed tunnel name is reserved by Wormhole. Choose a different name."),
    ("Invalid subdomain", False,
     "Wormhole refused the fixed tunnel name. Use 3–32 lowercase letters, digits or hyphens."),
    ("Subdomain limit reached", False,
     "This Wormhole account already holds its 3 fixed names and cannot release one. "
     "Use one of the names it already holds."),
    ("Invalid or expired token", False, SIGN_IN_NEEDED),
    ("Authentication required", False, SIGN_IN_NEEDED),
)


def fixed_name(text):
    """The operator's fixed tunnel name in the form Wormhole accepts, or '' for none."""
    name = str(text or "").strip().lower()
    if not name:
        return ""
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,30}[a-z0-9]", name):
        raise HostError("A fixed tunnel name is 3–32 lowercase letters, digits or hyphens, "
                        "starting and ending with a letter or digit.")
    if name in RESERVED_NAMES:
        raise HostError("That fixed tunnel name is reserved by Wormhole. Choose a different name.")
    return name
ARCHIVE_SIZE = 3645741
ARCHIVE_SHA256 = "2ce5e4ae45044231d31d42f221bbe1dee4af3b1f434c286d82f15ac540e8e0a7"
WINDOWS_SIZE = 8969216
WINDOWS_SHA256 = "7ecd85e1c545871f39ac0a4c64ffc06280f21bd7532aa127c6782c8816ae95ef"
DOWNLOAD_URL = f"https://github.com/MuhammadHananAsghar/wormhole/releases/download/v{VERSION}/wormhole_windows_amd64.zip"
NETWORK_HINT = "Check approved outbound HTTPS/WSS 443 to relay.wormhole.bar and *.wormhole.bar on both PCs."


def tunnel_event(line):
    """Only accept lifecycle messages, never request paths or arbitrary URLs."""
    line = re.sub(r"\x1b\[[0-9;]*m", "", line).strip()
    if "blocked-due-to-malware.ucl.ac.uk" in line:
        return "error", ("UCL is blocking the Wormhole connection. Ask IT to review wormhole.bar. "
                         "Certificate verification was not bypassed.")
    if "x509:" in line or "failed to verify certificate" in line:
        return "error", ("Wormhole TLS certificate verification failed. Check PC time and ask IT about filtering. "
                         "Certificate verification was not bypassed.")
    if line == "Error: custom subdomains require authentication. Run 'wormhole login' first":
        return "error", SIGN_IN_NEEDED
    # A refused fixed name. Anchored on the helper's own warning, so text a
    # stranger puts in a request cannot be read as a refusal.
    refused = re.fullmatch(r"(?:\S+ )?WRN (?:disconnected from relay|re-registration failed) "
                           r"error=.*registration failed: (.*)", line)
    if refused:
        for phrase, waiting_helps, message in _REFUSALS:
            if phrase in refused[1]:
                return ("name_busy", "") if waiting_helps else ("error", message)
        return None
    match = re.fullmatch(
        r"(?:\S+ )?INF (?:tunnel established|reconnected) url=https://"
        r"([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.wormhole\.bar)", line)
    if match and match[1] not in ("relay.wormhole.bar", "www.wormhole.bar"):
        return "registered", f"wss://{match[1]}/mexa"
    # 'online' is emitted BEFORE the URL; the registration line is authoritative.
    # Ignore the one-shot 'Forwarding' banner, which can contain a stale URL.
    if re.fullmatch(r"(?:\S+ )?INF status changed status=(?:connecting|reconnecting)", line):
        return "disconnected", ""
    return None


def helper_command(executable, port, name=""):
    # No inspector and no helper updater. Without a name the tunnel is anonymous
    # and its address is random; with one the helper uses its own stored sign-in.
    # Wormhole targets localhost; RelayService binds only 127.0.0.1.
    command = [str(executable), "http", str(port), "--headless", "--no-inspect"]
    return command + ["--subdomain", name] if name else command


def _hidden():
    return subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def account(executable):
    """GitHub user the helper is signed in as: a name, '' for none, None if it cannot say.

    ``wormhole status`` reads the helper's own file and contacts nothing.
    """
    try:
        result = subprocess.run([str(executable), "status"], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=5,
                                env=helper_environment(), creationflags=_hidden())
    except (OSError, subprocess.SubprocessError):
        return None
    text = result.stdout.decode("utf-8", errors="replace")
    match = re.search(r"^Logged in as: ([A-Za-z0-9-]{1,39})\s*$", text, re.MULTILINE)
    if match:
        return match[1]
    return "" if re.search(r"^Not logged in\.\s*$", text, re.MULTILINE) else None


def sign_in(executable, stop):
    """Run the helper's own GitHub sign-in, which opens the browser; return the user name.

    The helper keeps the resulting token in its own file. This app never reads it.
    """
    try:
        process = subprocess.Popen([str(executable), "login"], stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   env=helper_environment(), creationflags=_hidden())
    except OSError:
        raise HostError("Could not start the Wormhole helper for sign-in.") from None
    deadline = time.monotonic() + 150  # the helper itself gives up after two minutes
    try:
        while process.poll() is None:
            if stop.wait(.2) or time.monotonic() > deadline:
                raise HostError("Wormhole sign-in was cancelled or timed out.")
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(2)
    name = account(executable)
    if not name:
        raise HostError("Wormhole sign-in did not finish. Approve access in the browser "
                        "within two minutes, then try again.")
    return name


def cached_helper(selected=""):
    """The helper that would be used, if it is already on this PC; never downloads."""
    try:
        candidate = Path(selected) if selected else default_helper_path()
        return candidate if candidate.is_absolute() and candidate.is_file() else None
    except (HostError, OSError):
        return None


def default_helper_path():
    if os.name != "nt" or platform.machine().lower() not in ("amd64", "x86_64"):
        raise HostError("Automatic Wormhole download supports Windows x64. Select an official Wormhole executable for this platform.")
    root = os.environ.get("USERPROFILE", "")
    if not root or not Path(root).is_absolute():
        raise HostError("USERPROFILE is unavailable. Select an official Wormhole executable.")
    return Path(root) / ".flow-controller-v3" / "tools" / f"wormhole-{VERSION}" / "wormhole.exe"


def verify_cached(target):
    if target.is_symlink() or target.stat().st_size != WINDOWS_SIZE or file_digest(target) != WINDOWS_SHA256:
        raise HostError("Cached Wormhole helper failed verification; the existing file was not replaced. Select a fresh official executable.")


def prepare_helper(selected, stop, progress):
    if selected:
        candidate = Path(selected)
        if not candidate.is_absolute() or not candidate.is_file() or (os.name == "nt" and candidate.suffix.lower() != ".exe"):
            raise HostError("Select the official Wormhole executable using its full file path.")
        return candidate.resolve()
    target = default_helper_path()
    if target.exists() or target.is_symlink():
        verify_cached(target)
        return target
    progress("Downloading Wormhole 0.2.1 (3.6 MB); verifying the ZIP and executable SHA-256 before use…")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = binary = None
    try:
        request = urllib.request.Request(DOWNLOAD_URL, headers={"User-Agent": "FlowController-MEXA"})
        with urllib.request.urlopen(request, timeout=5) as response:
            if not response.url.startswith("https://"):
                raise HostError("Wormhole helper download must use HTTPS.")
            with tempfile.NamedTemporaryFile(dir=target.parent, prefix="download-", suffix=".zip.part", delete=False) as stream:
                temporary = Path(stream.name)
                digest, size = hashlib.sha256(), 0
                deadline = time.monotonic() + 120
                while not stop.is_set():
                    chunk = response.read(128 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > ARCHIVE_SIZE or time.monotonic() > deadline:
                        raise HostError("Wormhole download exceeded its size or time limit.")
                    stream.write(chunk)
                    digest.update(chunk)
        if stop.is_set():
            raise HostError("Temporary relay start cancelled")
        if size != ARCHIVE_SIZE or digest.hexdigest() != ARCHIVE_SHA256:
            raise HostError("Wormhole ZIP failed SHA-256 verification; it was not extracted or executed.")
        with zipfile.ZipFile(temporary) as archive:
            members = [entry for entry in archive.infolist() if entry.filename == "wormhole.exe"]
            if len(members) != 1 or members[0].file_size != WINDOWS_SIZE:
                raise HostError("Wormhole ZIP has an unexpected executable layout.")
            # Never extract archive paths. Copy only the exact, bounded member.
            with archive.open(members[0]) as source, tempfile.NamedTemporaryFile(
                    dir=target.parent, prefix="verified-", suffix=".exe.part", delete=False) as stream:
                binary = Path(stream.name)
                digest, size = hashlib.sha256(), 0
                while not stop.is_set():
                    chunk = source.read(128 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > WINDOWS_SIZE:
                        raise HostError("Wormhole executable exceeded its size limit.")
                    digest.update(chunk)
                    stream.write(chunk)
        if stop.is_set():
            raise HostError("Temporary relay start cancelled")
        if size != WINDOWS_SIZE or digest.hexdigest() != WINDOWS_SHA256:
            raise HostError("Wormhole executable failed SHA-256 verification; it was not executed.")
        try:
            # Exclusive atomic installation: never replace another instance's file.
            os.link(binary, target)
        except FileExistsError:
            verify_cached(target)
        return target
    except HostError:
        raise
    except (OSError, ValueError, zipfile.BadZipFile, KeyError):
        raise HostError("Could not download/install Wormhole. Check HTTPS access to GitHub or select an official executable manually.") from None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        if binary is not None:
            binary.unlink(missing_ok=True)
