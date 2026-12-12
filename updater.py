"""
Settings > Check for updates: find a newer release on GitHub and install it.

A running .exe can't overwrite itself, so the new version is downloaded next to it, checked against the
SHA-256 GitHub publishes for the release file, and a hidden PowerShell swaps the files once the app has
closed, then opens the new version. A copy that runs from source gets the release's source files instead
(with Git if its folder is a Git checkout). Only the Python standard library is used.
"""

import base64
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib

from twitch_api import APP_VERSION

REPO = "newbreedofbunny/doki-twitch-miner"
LATEST_API = f"https://api.github.com/repos/{REPO}/releases/latest"
REPO_URL = f"https://github.com/{REPO}"
RELEASES_PAGE = f"{REPO_URL}/releases/latest"
ASSET_NAME = "DokiTwitchMiner.exe"
USER_AGENT = f"DokiTwitchMiner/{APP_VERSION}"
MAX_EXE_BYTES = 200 * 2**20  # the real one is ~14 MB
MAX_SOURCE_BYTES = 50 * 2**20  # ~1 MB
CREATE_NO_WINDOW = 0x08000000


class UpdateError(Exception):
    """Something to show the user as-is (e.g. "couldn't reach GitHub")."""


def parse_version(text):
    """"v1.0.10" -> (1, 0, 10); () if there's no number."""
    return tuple(int(n) for n in re.findall(r"\d+", text or "")[:4])


def is_newer(latest, current=APP_VERSION):
    a, b = parse_version(latest), parse_version(current)
    width = max(len(a), len(b))
    return a + (0,) * (width - len(a)) > b + (0,) * (width - len(b))


def _get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as e:
        if e.code in (403, 429):
            raise UpdateError("GitHub is limiting update checks from your connection - try again in an hour") from e
        if e.code == 404:
            raise UpdateError("no release has been published yet") from e
        raise UpdateError(f"GitHub answered HTTP {e.code}") from e
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise UpdateError(f"couldn't reach GitHub ({getattr(e, 'reason', None) or e})") from e


def _release_file_url(url):
    """Only ever download this project's own release files."""
    p = urllib.parse.urlparse(url or "")
    return p.scheme == "https" and p.netloc == "github.com" and p.path.startswith(f"/{REPO}/releases/download/")


def latest_release():
    """GitHub's latest release -> {"version", "notes", "asset"}. asset is None if the release has no
    program file with a checksum: {"url", "size", "sha256"}."""
    data = _get_json(LATEST_API)
    version = (data.get("tag_name") or "").strip().lstrip("vV")
    if not parse_version(version):
        raise UpdateError("GitHub's latest release has no version number")
    asset = None
    for a in data.get("assets") or []:
        digest = (a.get("digest") or "").lower()
        if a.get("name") == ASSET_NAME and digest.startswith("sha256:") and _release_file_url(
                a.get("browser_download_url")):
            asset = {"url": a["browser_download_url"], "size": int(a.get("size") or 0), "sha256": digest[7:]}
    return {"version": version, "notes": (data.get("body") or "").strip(), "asset": asset}


def short_notes(body, max_lines=12, max_chars=700):
    """A release's notes (Markdown) as plain text short enough for a dialog."""
    lines = []
    for line in (body or "").splitlines():
        line = re.sub(r"^#+\s*", "", line.strip())
        line = re.sub(r"\*\*|__|`", "", line)
        line = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", line)
        if line or (lines and lines[-1]):
            lines.append(line)
    text = "\n".join(lines).strip()
    cut = "\n".join(text.splitlines()[:max_lines])[:max_chars]
    return cut + ("\n..." if cut != text else "")


def download(asset, dest, progress=None, cancel=None):
    """Download the release's program file to `dest`, checking its size and SHA-256 against what GitHub
    published. Nothing is left at `dest` unless it checks out. progress(done, total) is called as it goes."""
    total = asset["size"]
    if not 0 < total <= MAX_EXE_BYTES:
        raise UpdateError("the release file has an unexpected size")
    part = dest + ".part"
    sha, done = hashlib.sha256(), 0
    req = urllib.request.Request(asset["url"], headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp, open(part, "wb") as out:
            while True:
                if cancel is not None and cancel.is_set():
                    raise UpdateError("cancelled")
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                done += len(chunk)
                if done > total:
                    raise UpdateError("the download is bigger than GitHub says it should be")
                sha.update(chunk)
                out.write(chunk)
                if progress:
                    progress(done, total)
        if done != total:
            raise UpdateError("the download was cut short - try again")
        if sha.hexdigest() != asset["sha256"]:
            raise UpdateError("the download doesn't match GitHub's checksum - try again")
        with open(part, "rb") as f:
            if f.read(2) != b"MZ":
                raise UpdateError("the download isn't a Windows program")
        os.replace(part, dest)
        return dest
    except PermissionError as e:
        raise UpdateError(f"Windows won't let the miner write to {os.path.dirname(dest)} - move its .exe to a "
                          "folder of your own (e.g. your Desktop) or download the update yourself") from e
    except (urllib.error.URLError, OSError) as e:
        raise UpdateError(f"the download failed ({getattr(e, 'reason', None) or e})") from e
    finally:
        try:
            os.remove(part)  # only still there if something went wrong
        except OSError:
            pass


def update_source(folder, version):
    """Bring a copy that runs from source to release `version`. Either all its files are updated or none."""
    if os.path.exists(os.path.join(folder, ".git")):
        _update_checkout(folder, version)
    else:
        _replace_files(folder, _check_source(_download_source(version), version))


def _update_checkout(folder, version):
    """Fast-forward a Git checkout to the release. Git itself refuses if that would lose local changes."""
    git = shutil.which("git")
    if not git:
        raise UpdateError("the miner's folder is a Git checkout, but Git isn't installed")

    def run(*args):
        try:
            done = subprocess.run([git, "-C", folder, *args], capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=120, creationflags=CREATE_NO_WINDOW,
                                  stdin=subprocess.DEVNULL, env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
        except (OSError, subprocess.TimeoutExpired) as e:
            raise UpdateError(f"Git didn't work ({e})") from e
        lines = [line.strip() for line in done.stderr.splitlines() if line.strip()]
        why = (lines or ["no details"])[0].removeprefix("error: ").removeprefix("fatal: ").rstrip(":.")
        return done.returncode == 0, why

    tag = f"refs/tags/v{version}"
    ok, why = run("fetch", "--no-tags", REPO_URL, f"{tag}:{tag}")
    if not ok:
        raise UpdateError(f"Git couldn't download the release ({why})")
    ok, why = run("merge", "--ff-only", tag)
    if not ok:
        raise UpdateError(f"the miner's folder has changes of its own, so it was left alone ({why})")


def _download_source(version):
    url = f"{REPO_URL}/archive/refs/tags/v{version}.zip"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": USER_AGENT}),
                                    timeout=30) as resp:
            data = resp.read(MAX_SOURCE_BYTES + 1)
    except (urllib.error.URLError, OSError) as e:
        raise UpdateError(f"the download failed ({getattr(e, 'reason', None) or e})") from e
    if len(data) > MAX_SOURCE_BYTES:
        raise UpdateError("the download has an unexpected size")
    return data


def _check_source(data, version):
    """GitHub's source zip -> {relative path: contents}, once it's known to be a complete, working copy."""
    files = {}
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if sum(i.file_size for i in z.infolist()) > MAX_SOURCE_BYTES:
                raise UpdateError("the download has an unexpected size")
            for info in z.infolist():
                parts = info.filename.split("/")[1:]  # everything is inside one "<repo>-<version>" folder
                if info.is_dir() or not parts:
                    continue
                if any(p in ("", ".", "..") or re.search(r'[\\:*?"<>|]', p) for p in parts):
                    raise UpdateError("the download contains an unexpected file name")
                files[os.path.join(*parts)] = z.read(info)  # also checks the file's checksum
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError) as e:
        raise UpdateError("the download is damaged - try again") from e
    if f'APP_VERSION = "{version}"'.encode() not in files.get("twitch_api.py", b"") \
            or "twitch_drop_claimer.py" not in files:
        raise UpdateError(f"the download isn't v{version} of the miner")
    for name, content in files.items():
        if name.endswith(".py"):
            try:
                compile(content, name, "exec")
            except (SyntaxError, ValueError) as e:
                raise UpdateError(f"v{version} doesn't run on this version of Python ({name}: {e})") from e
    return files


def _replace_files(folder, files):
    """Write `files` into `folder`. If one can't be written, the ones already replaced are put back."""
    before = []  # (path, its old contents or None)
    try:
        for name, content in files.items():
            path = os.path.join(folder, name)
            old = None
            if os.path.exists(path):
                with open(path, "rb") as f:
                    old = f.read()
            if old == content:
                continue
            os.makedirs(os.path.dirname(path), exist_ok=True)
            before.append((path, old))
            with open(path + ".new", "wb") as f:
                f.write(content)
            os.replace(path + ".new", path)
    except OSError as e:
        for path, old in before:
            try:
                if os.path.exists(path + ".new"):
                    os.remove(path + ".new")
                if old is None:
                    if os.path.exists(path):
                        os.remove(path)
                else:
                    with open(path, "rb") as f:
                        changed = f.read() != old
                    if changed:
                        with open(path, "wb") as f:
                            f.write(old)
            except OSError:
                pass
        raise UpdateError(f"a file in {folder} couldn't be replaced, so nothing was changed ({e})") from e


def hidden_powershell(script, env=None):
    """Run a PowerShell script in the background, without a window, independent of this app (so it keeps
    running after the app closes)."""
    shell = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "WindowsPowerShell", "v1.0",
                         "powershell.exe")
    args = [shell if os.path.exists(shell) else "powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
            "Bypass", "-WindowStyle", "Hidden", "-EncodedCommand",
            base64.b64encode(script.encode("utf-16-le")).decode()]
    flags = CREATE_NO_WINDOW | 0x00000200  # CREATE_NEW_PROCESS_GROUP
    try:  # + CREATE_BREAKAWAY_FROM_JOB, so closing the app can't take the script with it
        return subprocess.Popen(args, creationflags=flags | 0x01000000, close_fds=True, env=env)
    except OSError:
        return subprocess.Popen(args, creationflags=flags, close_fds=True, env=env)


def ps_quote(text):
    return "'" + str(text).replace("'", "''") + "'"


def fresh_environment():
    """This process's environment without the one-file .exe's unpacking variables (_PYI_*), so the new
    version starts as a program of its own instead of looking for this one's (deleted) unpacked files."""
    return {k: v for k, v in os.environ.items() if not k.upper().startswith(("_PYI_", "_MEIPASS"))}


def schedule_install(new_file, exe, wait_pids, resume_mining=False):
    """Once `wait_pids` have exited, replace `exe` with `new_file` and open it. If the file can't be
    replaced within ~30 s (still in use, antivirus), the old version opens again and says so."""
    resume = ", '--resume-mining'" if resume_mining else ""
    script = "\n".join([
        "$ErrorActionPreference = 'SilentlyContinue'",
        f"foreach ($id in @({', '.join(str(int(p)) for p in wait_pids)})) {{ Wait-Process -Id $id -Timeout 60 }}",
        f"$new = {ps_quote(new_file)}",
        f"$exe = {ps_quote(exe)}",
        "$ok = $false",
        "for ($i = 0; $i -lt 60 -and -not $ok; $i++) {",
        "    try { Move-Item -LiteralPath $new -Destination $exe -Force -ErrorAction Stop; $ok = $true }",
        "    catch { Start-Sleep -Milliseconds 500 }",
        "}",
        "$dir = Split-Path -LiteralPath $exe",
        f"if ($ok) {{ Start-Process -FilePath $exe -WorkingDirectory $dir -ArgumentList '--updated-from', "
        f"{ps_quote(APP_VERSION)}{resume} }}",
        "else { Remove-Item -LiteralPath $new -Force",
        f"       Start-Process -FilePath $exe -WorkingDirectory $dir -ArgumentList '--update-failed'{resume} }}",
    ])
    return hidden_powershell(script, env=fresh_environment())


def schedule_restart(python, script_file, wait_pids, resume_mining=False):
    """For a copy that runs from source, after update_source: open it again once `wait_pids` have exited."""
    resume = ", '--resume-mining'" if resume_mining else ""
    quoted = '"' + script_file + '"'  # Start-Process doesn't quote arguments with spaces itself
    return hidden_powershell("\n".join([
        "$ErrorActionPreference = 'SilentlyContinue'",
        f"foreach ($id in @({', '.join(str(int(p)) for p in wait_pids)})) {{ Wait-Process -Id $id -Timeout 60 }}",
        f"Start-Process -FilePath {ps_quote(python)} -WorkingDirectory {ps_quote(os.path.dirname(script_file))} "
        f"-ArgumentList {ps_quote(quoted)}, '--updated-from', {ps_quote(APP_VERSION)}{resume}",
    ]))
