"""Pinned upstream NR payload. No setup scripts or embedded model DLLs are executed.

The upstream archive is downloaded from its official release, never bundled into
rtxForge. Its large support files remain disk-backed during the reviewed plan.
"""
from pathlib import Path
import json
import configparser
import shutil
import stat
import zipfile

import package_catalog
import skynizz_provider
import transactions as t

ROOT = Path(__file__).resolve().parents[1]
ID = "wilsjo2"
MAX_EXPANDED = 2 * 1024**3
MAX_MEMBER = 512 * 1024**2
IGNORE = {"!! EXTRACT ALL FILES TO GAME FOLDER !!", "setup_windows.bat",
          "setup_linux.sh", "SHA256SUMS.txt"}
REQUIRED = {"OptiScaler.dll", "OptiScaler.ini"}


def pinned():
    return json.loads((ROOT / "providers/lock.json").read_text(encoding="utf-8"))[ID]


def validate(record):
    expected = pinned()
    t.need(isinstance(record, dict) and all(record.get(k) == expected[k] for k in
        ("id", "family", "repo", "tag", "commit", "archive", "url", "sha256", "release_size", "license")),
        "Untrusted Wilsjo2 release identity")
    return dict(expected)


def recipe(record, mode, component=None):
    result = validate(record)
    if mode in ("nr-mfg", "mfg-only"):
        import universal_mfg_provider
        component = universal_mfg_provider.validate(component or universal_mfg_provider.pinned())
        t.need(component["version"] == "1.8.2", "Only the reviewed Universal MFG 1.8.2 API is supported.")
        result["mfg_component"] = component
    elif mode == "nr-only" and component:
        # Remember a removed component's pin for an exact future re-add.
        import universal_mfg_provider
        result["mfg_component"] = universal_mfg_provider.validate(component)
        t.need(result["mfg_component"]["version"] == "1.8.2", "Unknown retained Universal MFG API.")
    return result


def members(source):
    entries = source.infolist()
    t.need(len(entries) <= 1024, "Too many Wilsjo2 archive entries")
    seen, total, selected = set(), 0, []
    for entry in entries:
        # The pinned ZIP uses the Windows separator in its central directory.
        # Normalize before validation; never pass an archive name to extraction.
        name = entry.orig_filename.replace(chr(92), "/").rstrip("/")
        package_catalog.relative(name)
        key = name.casefold()
        t.need(key not in seen, "Case-colliding Wilsjo2 archive path")
        seen.add(key)
        mode = entry.external_attr >> 16
        t.need(stat.S_IFMT(mode) in (0, stat.S_IFREG, stat.S_IFDIR) and not entry.flag_bits & 1,
               "Linked, special or encrypted Wilsjo2 archive entry")
        total += entry.file_size
        t.need(total <= MAX_EXPANDED and entry.file_size <= MAX_MEMBER,
               "Wilsjo2 archive exceeds extraction limits")
        if entry.is_dir():
            continue
        if name in IGNORE:
            continue
        t.need(name in REQUIRED or name.startswith("OptiScaler/"), "Unexpected Wilsjo2 file: " + name)
        t.need(Path(name).name.casefold() not in {"nvngx_dlssnr.dll", "nvngx.dll_dlssnr.dll", "nvngx_dlssg.dll",
               "nvngx_dlss.dll", "nvngx_dlssd.dll", "sl.interposer.dll", "sl.dlss_g.dll"},
               "Unexpected bundled NVIDIA runtime: " + name)
        selected.append((entry, name))
    names = {name for _, name in selected}
    t.need(REQUIRED <= names and any(n.startswith("OptiScaler/nvfp4/") and ".sm89.cubin" in n for n in names),
           "Wilsjo2 release lacks the loader, settings, or Ada support files")
    return selected


def download_only(config, record):
    """Cache the immutable source archive and license before a review."""
    import packages
    from storage import storage
    record = validate(record)
    cache = storage(config, record["release_size"] + MAX_EXPANDED) / "packages" / record["sha256"]
    archive = packages.download(record["url"], cache / record["archive"],
                                expected=record["sha256"], size=record["release_size"])
    notice = record["license"]
    license_path = packages.download(notice["url"], cache / "Wilsjo2-LICENSE.txt",
                                     expected=notice["sha256"], size=notice["release_size"])
    return archive, license_path


def load_payload(engine, archive, record, mode="nr-only"):
    record = validate(record)
    archive = Path(archive)
    t.need(archive.is_file() and not archive.is_symlink() and archive.absolute() == archive.resolve()
           and archive.stat().st_size == record["release_size"], "Wilsjo2 archive size/type mismatch")
    t.need(t.digest(archive) == record["sha256"], "Wilsjo2 archive SHA-256 mismatch")
    work = engine._payload_workdir()
    with zipfile.ZipFile(archive) as source:
        for entry, name in members(source):
            # Validate the full ZIP member table, but do not decompress 1.7 GiB
            # of dedicated neural kernels when only MFG is requested.
            if mode == "mfg-only" and name.startswith(("OptiScaler/nvfp4/", "OptiScaler/weights/")):
                continue
            dest = work.root / ("dxgi.dll" if name == "OptiScaler.dll" else name)
            dest.parent.mkdir(parents=True, exist_ok=True)
            with source.open(entry) as reader, dest.open("xb") as writer:
                shutil.copyfileobj(reader, writer, 1024*1024)
            t.need(dest.stat().st_size == entry.file_size, "Wilsjo2 extracted size mismatch: " + name)
    payload = engine._collect_extracted_tree(work)
    loader = payload["dxgi.dll"]
    header = loader[:4096]
    t.need(skynizz_provider.amd64(header), "Wilsjo2 loader must be AMD64 PE")
    ini = payload["OptiScaler.ini"].decode("utf-8-sig")
    t.need("[DlssNr]" in ini and "RunBeforeSR=" in ini and "Passes=" in ini,
           "Unsupported Wilsjo2 settings schema")
    t.need(t.digest(archive) == record["sha256"], "Wilsjo2 archive changed during extraction")
    return payload, {**record, "provider":record["name"], "release":record, "path":str(archive)}


def select_mode_payload(payload, mode):
    if mode != "mfg-only":
        return payload
    return {name: data for name, data in payload.items()
            if not name.startswith(("OptiScaler/nvfp4/", "OptiScaler/weights/"))}


def configure(engine, source, saved=None, *, mode="nr-only", mfg_multiplier="auto", nr_strength=1.0,
              sharpening_strength=0.5, controls=None, mfg_component=None, game=None):
    """Apply documented upstream keys, not the private Skynizz bridge schema."""
    text = (saved if saved is not None else source).decode("utf-8-sig")
    if saved is None:
        for section, values in {
            "Log":{"LogToFile":"true", "LogLevel":"2"},
            "DlssNr":{"RunBeforeSR":"true", "FinishedPicture":"false", "Passes":"1",
                      "WorkingScale":"0.65", "Intensity":str(nr_strength), "Preset":"auto"},
        }.items():
            for key, value in values.items():
                text = engine.set_ini_value(text, section, key, value)
    # The standard upstream package does not contain any integrated MFG unlock.
    if mfg_component and mode != "nr-only":
        import universal_mfg_provider
        t.need(mfg_component.get("id") == universal_mfg_provider.ID,
               "Wilsjo2 can only be paired with the separately reviewed Universal MFG component.")
        text = universal_mfg_provider.configure(engine, text)
        # Upstream v0.10.3.3 implements plugin API v3. Use Universal's
        # documented real DLSS-G route rather than the private Skynizz bridge.
        for key, value in {"Enabled":"auto", "FGInput":"dlssg", "FGOutput":"dlssg",
                           "FGNvngxReplacement":"None"}.items():
            text = engine.set_ini_value(text, "FrameGen", key, value)
        if saved is None:
            for key, value in engine.visual_defaults(2, mfg_multiplier, .5)["DLSSG"].items():
                text = engine.set_ini_value(text, "DLSSG", key, value)
    else:
        text = engine.set_ini_value(text, "Plugins", "LoadAsiPlugins", "false")
        # Disable OptiScaler's replacement FG, not the game's native FG.
        for key, value in {"Enabled":"false", "FGInput":"nofg", "FGOutput":"nofg",
                           "FGNvngxReplacement":"None"}.items():
            text = engine.set_ini_value(text, "FrameGen", key, value)
    if game and Path(game.exe).name.casefold() in {"goweday-steam.exe", "goweday.exe"}:
        # Upstream issue #159: opt out of the UE XeSS input hook on this title.
        text = engine.set_ini_value(text, "Inputs", "EnableXeSSInputs", "false")
    if mode == "mfg-only":
        text = engine.set_ini_value(text, "DlssNr", "Enabled", "false")
    # The existing preset vocabulary uses numeric toggles and the exact
    # Skynizz keys. Map only the upstream controls that have equal semantics.
    validated = skynizz_provider.validate_controls(controls or {})
    mapped = {"enabled": "Enabled", "passes": "Passes", "work_scale": "WorkingScale",
              "intensity": "Intensity", "skin": "SkinStructure", "pre_sr": "RunBeforeSR",
              "style":"Style", "structure":"LocalStructure", "tone":"LocalTone"}
    if mode != "mfg-only":
        for name, key in mapped.items():
            if name not in validated:
                continue
            value = validated[name]
            if name in {"enabled","pre_sr"}:
                value = "true" if value else "false"
            elif name in {"passes","style"}:
                if name == "passes":
                    t.need(1 <= value <= 3, "Wilsjo2 supports one to three normal passes")
                value = str(int(value))
            else:
                value = format(value, ".8g")
            text = engine.set_ini_value(text, "DlssNr", key, value)
    parser = configparser.ConfigParser(interpolation=None, strict=True, inline_comment_prefixes=(";", "#"))
    parser.optionxform = str
    try:
        parser.read_string(text)
    except configparser.Error as error:
        raise t.Refusal("Wilsjo2 settings not parseable: " + str(error)) from error
    return text, dict(parser["DlssNr"]) if parser.has_section("DlssNr") else {}

def check_target(engine, game, baseline, mode, package_update=False):
    """Do not replace a different provider's installed recipe or unmanaged loader."""
    t.need(mode in ("nr-only", "nr-mfg", "mfg-only"), "Unsupported Wilsjo2 feature mode.")
    t.need(game.dlss, "Wilsjo2 requires a compatible game with DLSS.")
    if mode != "nr-only":
        t.need(game.dlssg, "Experimental Wilsjo2 plus Universal MFG requires game-native DLSS Frame Generation.")
        import universal_mfg_provider
        universal_mfg_provider.check_target(engine, game, baseline, package_update=package_update)
    t.need(getattr(engine, "DESKTOP_PLATFORM", "linux") == "windows",
           "Wilsjo2 on Proton has not been verified.")
    target = game.target_dir
    current = (baseline or {}).get("current") or {}
    t.need(not current or current.get("provider_id") == ID, "Restore the installed provider before switching to Wilsjo2.")
    t.need(not (target / "renodx-dlss5.addon64").exists(), "Another NR consumer is installed.")
    if not baseline:
        t.need(not (target / "OptiScaler.ini").exists() and not (target / "OptiScaler").exists(),
               "Existing OptiScaler runtime is unmanaged; restore it before installing Wilsjo2.")

def supported_controls():
    return {"enabled","passes","work_scale","intensity","skin","pre_sr","style","structure","tone"}


def unsupported_controls(controls):
    return sorted(set(controls or {}) - supported_controls())
