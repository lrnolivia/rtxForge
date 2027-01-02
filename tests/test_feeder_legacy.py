"""Exercise architecture-specific Feeder deploy, drift refusal and exact restore."""
import copy
import json
from pathlib import Path
import struct
import sys
import unittest
import zipfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import feeder_legacy as legacy
import feeder_provider as feeder
import nr_install
import transactions as t
from tests import test_feeder_provider as fixtures


def pe(machine, suffix=b''):
    data = bytearray(fixtures.pe(suffix))
    struct.pack_into('<H', data, 68, machine)
    return bytes(data)


class LegacyFeederTest(unittest.TestCase):
    def setUp(self):
        self.case = fixtures.FeederTest()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.e = self.case.e
        self.settings = self.case.settings
        original = legacy.lock()
        assets = {}
        data = {}
        for name, spec in original['assets'].items():
            data[name] = (pe(spec['machine'], name.encode()) if spec.get('machine') else
                          b'Version=0x287\n[General]\nOutputAPI=bestavailable\n[Glide]\nVideoCard=voodoo_2\n[DirectX]\nVideoCard=internal3D\nVRAM=256\nDisableAndPassThru=false\ndgVoodooWatermark=true\n')
            assets[name] = spec | {'sha256': t.sha(data[name]), 'size': len(data[name])}
        self.spec = original | {'assets': assets}
        self.asset_data = data
        replacement = patch.object(legacy, 'lock', lambda: copy.deepcopy(self.spec))
        replacement.start(); self.addCleanup(replacement.stop)
        folder = self.case.source / 'legacy'
        folder.mkdir()
        for name, contents in data.items():
            (folder / name).write_bytes(contents)

    def game(self, recipe):
        row = self.case.game(recipe)
        bits, api = recipe.split('-')
        (Path(row['game']) / row['exe']).write_bytes(pe(0x14c if bits == 'x86' else 0x8664, api.encode()))
        self.e.pe_imported_dlls = lambda exe: {api + '.dll'}
        return row

    def prepare(self, row, operation='install', **settings):
        return feeder.prepare({}, [row], 'nr-only', operation, self.settings | settings, self.e)

    def test_all_recipes_deploy_correct_architectures_preserve_tuning_and_restore(self):
        for recipe in sorted(legacy.RECIPES):
            with self.subTest(recipe=recipe):
                row = self.game(recipe)
                directory = Path(row['game'])
                before = self.case.files(row)
                scan = feeder.expand_rows(self.e, [row | {'native_dlss': False}])[0]
                self.assertTrue(scan['feeder_available'])
                self.assertIn('experimental', scan['nr_route_note'])
                review = self.prepare(row)
                self.assertFalse(review['blocked'], review['blocked'])
                self.assertEqual(self.case.files(row), before, 'review wrote game files')
                feeder.execute(review)
                preset = (directory / 'ReShadePreset.ini').read_text()
                self.assertIn('DLSS5_MV_PROVIDER=3' if recipe.endswith('d3d10') else 'DLSS5_MV_PROVIDER=5', preset)
                if not recipe.endswith('d3d10'):
                    self.assertNotIn('Lumenite_Kernel@', preset)
                loader = directory / 'dxgi.dll'
                self.assertEqual(legacy.machine(loader), 0x14c if recipe.startswith('x86') else 0x8664)
                if legacy.helper(recipe):
                    self.assertTrue((directory / 'host64/dlss5-feed-host64.exe').is_file())
                    self.assertEqual(legacy.machine(directory / 'host64/dxgi.dll'), 0x8664)
                    self.assertFalse((directory / 'renodx-dlss5.addon64').exists())
                    self.assertFalse((directory / 'nvngx_dlssnr.dll').exists())
                self.assertEqual(feeder.inspect(self.e, row)['nr_runtime']['version'], '310.9.16.0')
                self.assertTrue(feeder.inspect(self.e, row)['nr_enabled'], 'consumer and technique were checked in different processes')
                installed = feeder.expand_rows(self.e, [row])[0]
                self.assertEqual((installed['installed'], installed['blocked']), (True, ''))
                self.assertNotIn('feeder_drift', installed)
                control = legacy.runtime(directory, recipe) / 'ReShade.ini'
                text = control.read_text()
                self.assertEqual(t.ini(text)['RenoDX.DLSS5']['NeuralUplift'], '1')
                control.write_text(text + '\n[Depth fixture]\nSelected=keep\n')
                feeder.execute(self.prepare(row, 'apply', feature_controls={'intensity': .75}))
                self.assertEqual(t.ini(control.read_text())['RenoDX.DLSS5']['NRIntensity'], '0.75')
                self.assertIn('Selected=keep', control.read_text())
                if recipe.endswith('d3d9'):
                    wrapper = (directory / 'dgVoodoo.conf').read_text()
                    self.assertIn('OutputAPI=d3d11_fl11_0', wrapper)
                    self.assertIn('VRAM=1024', wrapper)
                    self.assertIn('VideoCard=voodoo_2', wrapper, 'changed unrelated Glide profile')
                feeder.execute(self.prepare(row, 'uninstall'))
                self.assertEqual(self.case.files(row), before)
                self.assertEqual(feeder.state(self.e, directory)['status'], 'restored')
                if legacy.helper(recipe):
                    self.assertFalse((directory / 'host64').exists(), 'restore left an empty helper directory that blocks reinstall')
                feeder.execute(self.prepare(row))
                feeder.execute(self.prepare(row, 'uninstall'))
                self.assertEqual(self.case.files(row), before)

    def test_changed_executable_or_payload_refuses_before_first_write(self):
        row = self.game('x86-d3d10')
        before = self.case.files(row)
        review = self.prepare(row)
        (Path(row['game']) / row['exe']).write_bytes(pe(0x14c, b'changed'))
        with self.assertRaisesRegex(t.Refusal, 'executable changed'):
            feeder.execute(review)
        self.assertEqual(set(self.case.files(row)), set(before))

    def test_restore_removes_the_older_split_render_pairing_in_the_feeder_transaction(self):
        row = self.game('x86-d3d9')
        directory = Path(row['game'])
        before = self.case.files(row)
        feeder.execute(self.prepare(row))
        addon = 'renodx-dlss5.addon64'
        model = nr_install.MODEL
        changed = 'changed.addon64'
        other = 'another-tool.addon64'
        for name, data in ((addon, b'Lecram'), (model, b'model'), (changed, b'changed since install'),
                           (other, b'another tool')):
            (directory / name).write_bytes(data)
        config = directory / 'ReShade.ini'
        config.write_bytes(config.read_bytes() + b'\n[RenoDX.DLSS5]\nNeuralUplift=1\n')
        receipt = nr_install._receipt(row)
        t.atomic_file(receipt, json.dumps({
            'schema': 1, 'route': 'existing-reshade', 'host': 'dxgi.dll',
            'setup': {'environment': {'addon': 'lecram'}}, 'settings_created': None,
            'files': {addon: t.sha(b'Lecram'), model: t.sha(b'model'), changed: t.sha(b'previous version')},
            'ini': {'RenoDX.DLSS5': {'NeuralUplift': None}},
        }).encode(), 0o600)
        installed = self.case.files(row)
        with patch.object(nr_install.hdr, '_eligible', return_value=(directory, directory / row['exe'], None, self.e)), \
                patch.object(nr_install.state_storage, 'storage', return_value=self.case.root):
            review = self.prepare(row, 'uninstall')
        self.assertFalse(review['blocked'], review['blocked'])
        self.assertIn('Changed since install, kept: ' + changed, review['rows'][0]['summary'])
        self.assertIn('Remove ' + addon, review['rows'][0]['detail'])
        self.assertEqual(self.case.files(row), installed)
        (directory / model).write_bytes(b'changed after review')
        with self.assertRaisesRegex(t.Refusal, 'Target drift'):
            feeder.execute(review)
        self.assertTrue(receipt.is_file())
        self.assertEqual(t.digest(config), installed['ReShade.ini'])
        (directory / model).write_bytes(b'model')
        unlink = Path.unlink

        def fail_model(path, *args, **kwargs):
            if path == directory / model:
                raise OSError('fixture removal failure')
            return unlink(path, *args, **kwargs)

        with patch.object(Path, 'unlink', fail_model), self.assertRaisesRegex(t.Refusal, 'fixture removal failure'):
            feeder.execute(review)
        self.assertEqual(self.case.files(row), installed)
        feeder.execute(review)
        self.assertFalse(receipt.exists())
        self.assertEqual(self.case.files(row), before | {changed: t.sha(b'changed since install'), other: t.sha(b'another tool')})
        self.assertEqual(feeder.state(self.e, directory)['status'], 'restored')

    def test_previous_helper_cache_refreshes_during_repair_and_restores(self):
        row = self.game('x86-d3d9')
        directory = Path(row['game'])
        before = self.case.files(row)
        feeder.execute(self.prepare(row))
        name = 'dlss5-feed.addon32'
        previous = (directory / name).read_bytes()
        previous_record = legacy.owned_assets(self.e)
        old = self.spec['assets'][name]
        current = pe(0x14c, b'current feeder')
        self.spec['previous_assets'] = {name: [{'version': 'old Feeder', **old}]}
        self.spec['assets'][name] = old | {'sha256': t.sha(current), 'size': len(current)}
        self.assertIsNone(legacy.owned_assets(self.e))
        current_file = self.case.root / 'new-addon32'
        current_file.write_bytes(current)

        def download(engine):
            record = previous_record | {'files': previous_record['files'] | {name: feeder.cache(engine, current_file)}}
            t.atomic_file(legacy.store_path(engine), json.dumps(record).encode(), 0o600)
            return legacy.owned_assets(engine)

        with patch.object(legacy, 'download_assets', side_effect=download) as fetch:
            review = self.prepare(row, 'repair')
        self.assertFalse(review['blocked'], review['blocked'])
        fetch.assert_called_once_with(self.e)
        self.assertEqual((directory / name).read_bytes(), previous)
        feeder.execute(review)
        self.assertEqual((directory / name).read_bytes(), current)
        feeder.execute(self.prepare(row, 'uninstall'))
        self.assertEqual(self.case.files(row), before)

    def test_restore_preserves_helper_diagnostics_without_blocking_reinstall(self):
        row = self.game('x86-d3d9')
        directory = Path(row['game'])
        feeder.execute(self.prepare(row))
        diagnostics = ['ReShade.log', 'nvngx_dlssd_310_9_0.log', 'nvsdk_ngx.log',
                       'ReShade.ini.renodx-dlss5-pre-v4-migration-20261030-181313.bak']
        for name in diagnostics:
            (directory / 'host64' / name).write_bytes(b'diagnostic')
        feeder.execute(self.prepare(row, 'uninstall'))
        review = self.prepare(row)
        self.assertFalse(review['blocked'], review['blocked'])
        feeder.execute(review)
        feeder.execute(self.prepare(row, 'uninstall'))
        for name in diagnostics:
            self.assertEqual((directory / 'host64' / name).read_bytes(), b'diagnostic')
        (directory / 'host64' / 'foreign.dll').write_bytes(b'another tool')
        self.assertIn('A host64 folder already exists', self.prepare(row)['blocked'][0]['reason'])

    def test_overlay_updates_every_recipe_without_replacing_helper_or_translation(self):
        sys.path.insert(0,str(ROOT/'windows/engine-host'))
        import overlay_package_routes as routes
        import global_controls as bulk
        for recipe in sorted(legacy.RECIPES):
            with self.subTest(recipe=recipe):
                row=self.game(recipe);directory=Path(row['game']);before=self.case.files(row)
                feeder.execute(self.prepare(row))
                path=feeder.state_dir(self.e,directory)/'baseline.json'
                record=t.read_json(path)
                # Simulate an installation from before legacy panel ownership.
                for name in legacy.panel_names(recipe):
                    record['originals'].pop(name,None);record['installed_hashes'].pop(name,None)
                t.atomic_file(path,json.dumps(record).encode(),0o600)
                originals=copy.deepcopy(record['originals']);installed=self.case.files(row)
                bundled={}
                for name in feeder.PANELS + feeder.OPTIONAL_PANELS:
                    contents=pe(0x8664,b'updated '+name.encode())
                    item=self.case.root/('panel-'+name);item.write_bytes(contents)
                    bundled[name]={'path':str(item),'sha256':t.sha(contents)}
                params={'target_games':[str(directory)],'overlay_theme':'light','overlay_welcome':False}
                with patch.object(feeder,'panel',return_value=bundled),patch.object(bulk,'anti_cheat',return_value=None):
                    plan,_=routes.feeder_plan(self.e,path,params,lambda _:False)
                    self.assertEqual(self.case.files(row),installed,'review changed game')
                    self.assertIsNotNone(plan)
                    bulk.execute({'engine':self.e,'plans':[plan]})
                changed=self.case.files(row)
                import cross_os
                allowed=set(legacy.panel_names(recipe))|{'ReShade.ini','host64/ReShade.ini',cross_os.MARKER}
                for name,data in installed.items():
                    if name not in allowed:self.assertEqual(changed[name],data,name)
                for name in legacy.panel_names(recipe):
                    self.assertEqual(legacy.machine(directory/name),0x8664)
                updated=feeder.state(self.e,directory)
                shared=cross_os.read(directory)
                self.assertEqual(shared['legacy_recipe'],recipe)
                self.assertEqual(shared['files'],updated['installed_hashes'])
                self.assertEqual({k:v for k,v in updated['originals'].items() if k in originals},originals)
                # A replaced panel is refused; it never becomes an original.
                panel=directory/next(iter(legacy.panel_names(recipe)));saved=panel.read_bytes()
                panel.write_bytes(b'foreign')
                with patch.object(feeder,'panel',return_value=bundled),self.assertRaises(t.Refusal):
                    routes.feeder_plan(self.e,path,params,lambda _:False)
                panel.write_bytes(saved)
                feeder.execute(self.prepare(row,'uninstall'))
                self.assertEqual(self.case.files(row),before,'restore left legacy panel files')

    def test_manual_exe_rechecks_feeder_when_other_binaries_ship_dlss(self):
        row = self.game('x86-d3d9') | {'native_dlss': True, 'executable_selected': True}
        found = feeder.expand_rows(self.e, [row])[0]
        self.assertTrue(found['feeder_available'])
        self.assertEqual(found['install_provider'], 'feeder')
        self.assertFalse(found['blocked'])

    def test_foreign_helper_and_anticheat_are_not_adopted(self):
        row = self.game('x86-d3d9')
        directory = Path(row['game'])
        (directory / 'host64').mkdir()
        (directory / 'host64/save.dat').write_bytes(b'keep')
        before = self.case.files(row)
        self.assertTrue(self.prepare(row)['blocked'])
        self.assertEqual(self.case.files(row), before)
        self.assertTrue(self.prepare(row | {'anti_cheat': True})['blocked'])

    def test_download_checks_archive_members_and_keeps_the_last_verified_stack(self):
        for index, source in enumerate(self.spec['sources']):
            archive = self.case.root / f'support-{index}.zip'
            with zipfile.ZipFile(archive, 'w') as zipped:
                for member, name in source['members'].items():
                    zipped.writestr(member, self.asset_data[name])
            source.update(download_url=archive.as_uri(), archive_name=archive.name,
                          archive_size=archive.stat().st_size, archive_sha256=t.digest(archive))
        result = legacy.download_assets(self.e)
        self.assertEqual(set(result['files']), set(self.spec['assets']))
        before = legacy.store_path(self.e).read_bytes()
        source = self.spec['sources'][0]
        archive = self.case.root / 'changed-support.zip'
        with zipfile.ZipFile(archive, 'w') as zipped:
            for member, name in source['members'].items():
                zipped.writestr(member, self.asset_data[name].replace(b'MZ', b'ZZ', 1))
        source.update(download_url=archive.as_uri(), archive_name=archive.name,
                      archive_size=archive.stat().st_size, archive_sha256=t.digest(archive))
        with self.assertRaisesRegex(t.Refusal, 'support file changed'):
            legacy.download_assets(self.e)
        self.assertEqual(legacy.store_path(self.e).read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
