"""Bounded, non-executing Wilsjo2 archive validation."""
import sys
from pathlib import Path
import io
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import wilsjo2_provider as provider
import transactions as t


def fixture(extra=()):
    f = io.BytesIO()
    with zipfile.ZipFile(f, "w") as z:
        for name, data in [("OptiScaler.dll", b"MZ"), ("OptiScaler.ini", b"[DlssNr]"),
                           ("OptiScaler/nvfp4/fp8/fixture.sm89.cubin", b"kernel"),
                           ("setup_windows.bat", b"not executed"), *extra]:
            z.writestr(name, data)
    f.seek(0)
    return zipfile.ZipFile(f)


class Wilsjo2ArchiveTest(unittest.TestCase):
    def test_pin_and_exact_release_identity(self):
        record = provider.pinned()
        self.assertEqual(provider.validate(record), record)
        for key, value in [("url", "https://invalid.example/"), ("sha256", "0"*64),
                           ("release_size", 1), ("commit", "0"*40)]:
            with self.subTest(key=key), self.assertRaises(t.Refusal):
                provider.validate(dict(record, **{key:value}))

    def test_mfg_only_omits_neural_kernel_assets_but_retains_shared_loader(self):
        payload = {"dxgi.dll": b"loader", "OptiScaler/nvfp4/large.bin": b"kernel",
                   "OptiScaler/libxess.dll": b"shared"}
        self.assertEqual(provider.select_mode_payload(payload, "mfg-only"), {
            "dxgi.dll": b"loader", "OptiScaler/libxess.dll": b"shared"})
        self.assertEqual(provider.select_mode_payload(payload, "nr-mfg"), payload)
        recipe = provider.recipe(provider.pinned(), "nr-mfg")
        self.assertEqual(recipe["mfg_component"]["version"], "1.8.2")
        self.assertEqual(provider.recipe(recipe, "nr-only", recipe["mfg_component"])["mfg_component"],
                         recipe["mfg_component"])

    def test_only_pinned_layout_and_scripts_not_extracted(self):
        with fixture() as z:
            self.assertEqual({name for _,name in provider.members(z)},
                {"OptiScaler.dll", "OptiScaler.ini", "OptiScaler/nvfp4/fp8/fixture.sm89.cubin"})

    def test_canonicalizes_windows_path_but_rejects_escape_collision_and_models(self):
        with fixture([(r"OptiScaler\nvfp4\extra.txt", b"fixture")]) as z:
            self.assertIn("OptiScaler/nvfp4/extra.txt", {name for _,name in provider.members(z)})
        for name in ["../escape.dll", r"OptiScaler\..\escape.dll",
                     "OptiScaler/../escape.dll", "OPTISCALER.DLL", "nvngx_dlssnr.dll",
                     "OptiScaler/nvngx_dlssnr.dll"]:
            with self.subTest(name=name), fixture([(name,b"x")]) as z:
                with self.assertRaises((t.Refusal, ValueError)):
                    provider.members(z)
