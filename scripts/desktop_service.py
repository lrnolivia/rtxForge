"""Toolkit-free desktop operations. A UI owns selection and review; writes stay explicit."""
from pathlib import Path
import rtxforge as app
import discovery,planning,packages,profiles,cleanup,transactions as t
import re,datetime,hardware,engine_bridge,library_media,cross_os,proton_prefix,operation_session
from types import SimpleNamespace
from storage import storage

UNREADABLE_RECORD=('This game was set up with rtxForge on another system, but its files are not readable here '
                   '(owned by another user). Make them yours, then refresh: sudo chown -R "$USER" "{folder}"')

def installed_oses_from_state(target):
    """The OSes recorded in a game's shared state (cross_os_extras), or [] when unreadable."""
    import json
    try:
        data=json.loads((cross_os.shared_state(target)/'baseline.json').read_text(encoding='utf-8'))
    except (OSError,ValueError):
        return []
    extras=data.get('cross_os_extras') if isinstance(data,dict) else None
    return [name for name in ('windows','linux') if isinstance(extras,dict) and name in extras]


class DesktopService:
    def __init__(self,provider=None):
        self.config=app.load_provider(provider)
        if cross_os.THIS_OS=='linux':
            import linux_runtime
            self.overlay_refresh=linux_runtime.refresh_installed_overlays(self.config)

    def hardware(self):return hardware.detect()

    def libraries(self):
        return sorted(discovery.candidate_libraries(),key=discovery.count_manifests,reverse=True)

    def scan(self,library,extra=()):
        found=discovery.discover_games(Path(library),discovery.discover_nonsteam_roots(Path(library),[]),include_unavailable=True) if library else []
        for path in extra:
            p=Path(path).resolve()
            g=discovery.inspect_game(discovery.Game('',p.name,str(p),'Folder'))
            if g.exe:found.append(g)
        engine=engine_bridge.module(self.config)
        rows=[];seen=set()
        for g in found:
            root=Path(g.root).resolve()
            if str(root) in seen:continue
            seen.add(str(root))
            native=any(Path(p).name.lower() in ('nvngx_dlssg.dll','sl.dlss_g.dll') and 'optiscaler' not in [q.lower() for q in Path(p).relative_to(g.root).parts] for p in g.upscalers)
            reason='No Windows executable found' if not g.exe else 'Anti-cheat detected' if g.anti_cheat else 'No native DLSS-G detected' if not native else ''
            exe=Path(g.exe).relative_to(g.root).as_posix() if g.exe else ''
            config=Path(g.exe).parent/'OptiScaler.ini' if g.exe else root/'OptiScaler.ini'
            ini=discovery.get_ini_values_all(config)
            installed=config.is_file()
            fg=ini.get('FrameGen',{}) if installed else {}
            fg_input=fg.get('FGInput','').lower();replacement=fg.get('FGNvngxReplacement','').lower()
            if fg_input=='dlssg' and replacement in ('','auto','none'):mfg_route='Native Streamline DLSS-G'
            elif fg_input=='nvngxfg' and replacement=='arturs':mfg_route='Enabler compatibility'
            elif installed:mfg_route='Custom / legacy FG route'
            else:mfg_route='Not installed'
            row={'name':g.name,'game':str(root),'exe':exe,'source':g.type,'blocked':reason,'appid':g.appid,
                 'library':str(library or root.parent),'installed':installed,'mfg_route':mfg_route,
                 'profile':('NR + MFG' if ini.get('DlssNr',{}).get('Enabled','false').lower()=='true' else 'MFG Only') if installed else 'Not installed'}
            row['native_dlss']=any(Path(p).name.lower()=='nvngx_dlss.dll' and 'optiscaler' not in [q.lower() for q in Path(p).relative_to(g.root).parts] for p in g.upscalers)
            row['anti_cheat']=bool(g.anti_cheat)
            row['native_dlssg']=native
            if installed:
                nr_values=ini.get('DlssNr',{});sharp_values=ini.get('Sharpness',{})
                row['nr_enabled']=nr_values.get('Enabled','false').split(';',1)[0].strip().lower()=='true'

                try:
                    intensity=float(nr_values.get('Intensity','').split(';',1)[0].strip())
                    skin=float(nr_values.get('SkinStructure','').split(';',1)[0].strip())
                    row['nr_strength']=(
                        round(intensity,1)
                        if 0.0<=intensity<=2.0 and abs(intensity-skin)<0.00001
                        else None
                    )
                except (TypeError,ValueError):
                    row['nr_strength']=None

                try:
                    sharp=float(sharp_values.get('Sharpness','').split(';',1)[0].strip())
                    row['sharpening_strength']=round(sharp,1) if 0.0<=sharp<=1.0 else None
                except (TypeError,ValueError):
                    row['sharpening_strength']=None
                try:
                    raw=ini.get('DLSSG',{}).get('OverrideInterpolationCount','auto').split(';',1)[0].strip()
                    count=int(raw) if raw.lower() != 'auto' else None
                    row['mfg_multiplier']='auto' if count is None else 0 if count==0 else count+1 if count in range(1,6) else None
                except ValueError:row['mfg_multiplier']=None
                # The shared MFG preset replays from the INI: Dynamic plus the dormant saved choice.
                try:
                    force=ini.get('DLSSG',{}).get('OverrideForceDMFG','false').split(';',1)[0].strip().lower()
                    row['dynamic_mfg']=1 if force in ('true','1') else 0
                    saved=ini.get('rtxForge.Presets',{})
                    mode=int(saved.get('MfgMode','').split(';',1)[0].strip() or -1)
                    ratio=int(saved.get('MfgMultiplier','').split(';',1)[0].strip() or -1)
                    if mode in (0,1,2):row['mfg_saved_mode']=mode
                    if ratio in range(2,7):row['mfg_saved_multiplier']=ratio
                except (ValueError,AttributeError):pass
                try:
                    baseline=engine.load_baseline(config.parent)
                    current=(baseline or {}).get('current') or {}
                    if current.get('feature_mode'):
                        row['feature_mode']=current['feature_mode']
                        row['profile']={'nr-mfg':'NR + MFG','nr-only':'NR Only','mfg-only':'MFG Only'}.get(current['feature_mode'],'Unknown')
                        row['runtime_provider']=current.get('provider_id','y4my')
                        # An NR-only install is judged in the mode it runs: it needs
                        # native DLSS, not native frame generation. (Windows judges
                        # installed rows in their own mode in rtxforge_win_host._scan.)
                        if (cross_os.THIS_OS=='linux' and current['feature_mode']=='nr-only' and row['native_dlss']
                                and row['blocked']=='No native DLSS-G detected'):
                            row['blocked']=''
                        if row['runtime_provider']=='skynizz':
                            import skynizz_provider
                            row['feature_controls']=skynizz_provider.read_controls(config)
                        archive = current.get('archive') or {}
                        release = archive.get('release') or {}
                        row['installed_package_archive'] = archive.get('name')
                        row['installed_package_version'] = release.get('tag') or release.get('version')
                        model = current.get('nr_runtime')
                        if isinstance(model, dict):
                            row['nr_runtime'] = {key: model[key] for key in ('version', 'sha256') if key in model}
                        component = release.get('mfg_component')
                        universal=bool(component) and component.get('id')=='universal' and current['feature_mode']!='nr-only'
                        row['dynamic_mfg_available']=current.get('provider_id')=='skynizz' and not component
                        if universal:
                            # Only where the plugin has seen the game's DLSS-G report Dynamic support.
                            import universal_mfg_provider
                            support=universal_mfg_provider.dynamic_support(config.parent)
                            row['dynamic_mfg_available']=support is True
                            row['dynamic_mfg_detail']=('' if support else 'Not supported by this game' if support is False
                                                       else 'Launch the game once to check Dynamic support')
                        row['effects_enabled']=ini.get('DLSSG',{}).get('AdaMfgUnlock','false').lower()=='true'
                        if universal:
                            row['effects_enabled']=ini.get('Plugins',{}).get('LoadAsiPlugins','false').split(';',1)[0].strip().lower()=='true'
                            row['mfg_route']='Native DLSS-G · Universal MFG '+component.get('version','')
                        elif component and component.get('id')!='universal' and current['feature_mode']!='nr-only':
                            import ada_mfg_provider
                            try:
                                row.update(ada_mfg_provider.configured_state(config.parent,component))
                                row['effects_enabled']=row['nr_enabled'] or row['mfg_enabled']
                            except (t.Refusal,ValueError,OSError):
                                row['mfg_multiplier']=None
                except (engine.Stop,OSError,ValueError):pass
            if g.manifest:
                try:
                    text=Path(g.manifest).read_text()
                    for key,out in [('SizeOnDisk','size_bytes'),('LastUpdated','updated')]:
                        match=re.search(r'"'+key+r'"\s+"(\d+)"',text)
                        if match:row[out]=int(match[1])
                except OSError:pass
            # Which rtxForge installed these features (shared record in the game folder).
            target=Path(g.exe).parent if g.exe else root
            record=cross_os.read(target)
            row['installed_on']=record['os'] if record else (cross_os.THIS_OS if installed else None)
            if not record and cross_os.unreadable(target):
                # Written by the other OS with permissions this user cannot read. Never offer
                # Adoption over it; the game cannot read those files under Proton either.
                row.update(installed=True,installed_on=None,record_unreadable=True,
                           blocked=UNREADABLE_RECORD.format(folder=target))
            if record and isinstance(record.get('provider'), dict):
                provider = record['provider']
                provider_id = provider.get('id')
                if provider_id and provider_id == row.get('runtime_provider') and provider_id != 'feeder':
                    row['installed_package_version'] = row.get('installed_package_version') or provider.get('version')
            if record and record['os']!=cross_os.THIS_OS:
                # Set Up (adapt) takes the other OS's install over instead of reinstalling it.
                try:local=engine.load_baseline(target)
                except (engine.Stop,OSError,ValueError):local=None
                row['adaptable']=bool(cross_os.adoptable(target,cross_os.THIS_OS,(local or {}).get('cross_os_revision')))
            if record and record['os']=='windows' and cross_os.THIS_OS=='linux':
                row['linux_ready']=bool(proton_prefix.load_record(engine_bridge.prefix_state(engine,SimpleNamespace(target_dir=target))))
            if record and record.get('shared_state'):
                # Every OS that has set this install up, kept in the shared state (adapting rewrites the record's owner).
                row['installed_oses']=installed_oses_from_state(target)
            rows.append(row)
        settings=library_media.load_settings(self.config)
        # Feeder NR installs (and Mass Effect LE's three games) are recognised the same way as on Windows.
        import feeder_provider
        rows=feeder_provider.expand_rows(engine,rows,selected=settings.get('runtime_provider')=='feeder')
        import package_adoption
        package_adoption.decorate(engine,rows)
        import vulkan_app
        vulkan_app.decorate(rows,self.config,selected=settings.get('runtime_provider')=='vulkan-native')
        import package_drift
        package_drift.decorate(engine,rows)
        for row in rows:
            if row.get('vulkan_windows') and 'linux_ready' not in row:
                # A Windows Vulkan install from before it wrote its record: ready once adapted here.
                target=(Path(row['game'])/row['exe']).parent
                row['linux_ready']=bool(proton_prefix.load_record(engine_bridge.prefix_state(engine,SimpleNamespace(target_dir=target))))
        for row in rows:
            # Windows and Linux marks: the installing OS, every OS in the shared state, and Linux
            # for a Windows install set up here (Adapt to Linux).
            oses=set(row.get('installed_oses') or [])
            if row.get('installed') and row.get('installed_on') in ('linux','windows'):oses.add(row['installed_on'])
            if row.get('installed') and row.get('installed_on')=='windows' and row.get('linux_ready'):oses.add('linux')
            row['installed_oses']=[name for name in ('windows','linux') if name in oses]
        return sorted(rows,key=lambda r:r['name'].casefold())

    def scan_all(self,extra=()):
        import ui
        rows=[];seen=set();libraries=self.libraries()
        for index,library in enumerate(libraries):
            for row in ui.work(f'Scanning library {index+1}/{len(libraries)}',self.scan,library):
                if row['game'] not in seen:rows.append(row);seen.add(row['game'])
        for row in self.scan(None,extra):
            if row['game'] not in seen:rows.append(row);seen.add(row['game'])
        return sorted(rows,key=lambda r:r['name'].casefold())

    def prepare(self,rows,mode,operation,adopt=False,visual_settings=None,save_defaults=False,scope=None,_provider=None):
        import ui
        # Every route (engine, Feeder, Adoption) acts only on the reviewed games:
        # an empty or stale selection refuses instead of widening to the library.
        # Saving library defaults with no games selected changes no game.
        defaults_only=rows==[] and operation=='reset' and bool(save_defaults) and scope is None
        if not defaults_only:engine_bridge.check_scope(rows,scope)
        if operation in ('install','update','repair','adopt-clean'):
            host=self.hardware()
            if not host['ready']:return {'kind':'batch','operation':operation,'title':operation.title(),'plans':[],'rows':[],'blocked':[{'name':'Hardware check','reason':host['reason']}]}
        settings=library_media.load_settings(self.config)
        if visual_settings is not None:settings.update(visual_settings)
        if scope is not None:settings['operation_scope']=scope
        settings['defaults_only']=defaults_only
        if operation == 'update':
            return self._prepare_feature_update(rows, settings)
        if operation in ('adopt', 'adopt-clean'):
            import package_adoption
            return package_adoption.prepare(self.config, rows, operation, settings)
        settings['apply_requested_presets']=operation=='install' and visual_settings is not None
        if operation=='install' and rows and all(row.get('installed_on')=='windows' for row in rows) and cross_os.THIS_OS=='linux':
            return self.prepare_adapt(rows,mode,settings)
        # A single installed Linux game's repair follows its recorded package
        # and profile, even if library defaults now select a different route.
        installed_repair = (operation == 'repair' and len(rows) == 1 and rows[0].get('installed')
                            and rows[0].get('installed_on') != 'windows')
        if installed_repair:
            provider = rows[0].get('runtime_provider')
            installed_mode = rows[0].get('feature_mode')
            if not provider or installed_mode not in ('nr-only', 'nr-mfg', 'mfg-only'):
                return {'kind': 'batch', 'operation': operation, 'title': 'Update Features',
                        'plans': [], 'rows': [], 'blocked': [{'name': rows[0]['name'],
                        'reason': 'The installed package or feature profile could not be verified.'}]}
            settings['runtime_provider'] = provider
            mode = installed_mode
        # A selection over several routes is one review prepared route by route,
        # with the rules every rtxForge app uses (scripts/review_plan.py).
        if (_provider is None and not installed_repair and not defaults_only and len(rows) > 1
                and operation in ('install', 'repair', 'uninstall', 'reset')):
            routed = self._prepare_routes(rows, mode, operation, adopt, visual_settings, save_defaults, scope, settings)
            if routed is not None:
                return routed
        if _provider is not None:
            settings['runtime_provider'] = _provider
        # Confirmed Vulkan games use the Vulkan package automatically, as Feeder games use Feeder NR.
        # It always brings frame generation, so NR Only keeps the DLSS package's own route.
        if settings.get('runtime_provider')=='vulkan-native' or (not installed_repair and rows and all(row.get('runtime_provider')=='vulkan-native'
                or mode in ('nr-mfg','mfg-only') and row.get('install_provider')=='vulkan-native' and row.get('vulkan_available') is True for row in rows)):
            import vulkan_app
            return vulkan_app.prepare(self.config,rows,mode,operation,settings,engine_bridge.module(self.config))
        feeder = settings.get('runtime_provider') == 'feeder'
        # Restoring an installed Feeder setup must use its actual ownership,
        # regardless of the package currently selected for new installations.
        if feeder or (not installed_repair and rows and all(row.get('runtime_provider') == 'feeder'
                                  or row.get('install_provider') == 'feeder' and row.get('feeder_available') is True for row in rows)
                      and operation in ('install', 'uninstall', 'repair', 'reset', 'apply')):
            import feeder_provider
            # Presets reach a Feeder game through its ReShade.ini ('apply'), as on Windows and
            # in Game Mode; Feeder has no preset reset of its own.
            if operation == 'reset' and visual_settings is not None:
                operation = 'apply'
            return feeder_provider.prepare(self.config, rows, 'nr-only' if not feeder and mode != 'mfg-only' else mode, operation,
                                           settings, engine_bridge.module(self.config))
        review=engine_bridge.prepare(self.config,rows,mode,operation,settings)
        if save_defaults and operation=='reset':review['save_defaults']={k:settings[k] for k in ('nr_strength','sharpening_strength','mfg_multiplier','dynamic_mfg','mfg_saved_mode','mfg_saved_multiplier','feature_controls') if k in settings}
        return review

    def _prepare_feature_update(self, rows, settings):
        from collections import defaultdict
        import feeder_provider
        import package_drift
        import vulkan_app

        groups = defaultdict(list)
        review = dict(kind='feature-update', operation='update', title='Review feature updates and repairs',
                      plans=[], rows=[], blocked=[], companions=[])
        roots = []
        for row in rows:
            root = Path(row['game']).resolve()
            t.need(not any(root.is_relative_to(other) or other.is_relative_to(root) for other in roots),
                   'Duplicate or overlapping game selection; refresh the library')
            roots.append(root)
            provider, mode = row.get('runtime_provider'), row.get('feature_mode')
            if not row.get('installed'):
                reason = 'No features installed'
            elif row.get('executable_error') or not row.get('exe'):
                reason = row.get('executable_error') or 'The installed executable could not be verified'
            elif row.get('installed_on') in cross_os.OPERATING_SYSTEMS and row['installed_on'] != cross_os.THIS_OS:
                reason = 'Update this installation in rtxForge on ' + ('Windows' if row['installed_on'] == 'windows' else 'Linux')
            elif provider not in ('skynizz', 'y4my', 'dlss-unlocked', 'feeder', 'vulkan-native', 'wilsjo2'):
                reason = 'No published update for this installed package'
            elif mode not in ('nr-only', 'nr-mfg', 'mfg-only'):
                reason = 'The installed feature mode could not be verified'
            else:
                # Check the exact installation again: scan hashes may not have
                # finished, or another updater may have changed files since scan.
                try:
                    if provider == 'feeder':
                        found = feeder_provider.inspect(engine_bridge.module(self.config), row, cached=False, tolerate=True)
                        drift = found.get('drift') if found.get('managed') else []
                    elif provider == 'vulkan-native':
                        drift = []
                    else:
                        engine = engine_bridge.module(self.config, provider, mode)
                        game = engine_bridge.game(engine, row)
                        drift = package_drift.check(engine, game.target_dir, fresh=True)
                    action = 'repair' if drift else 'update'
                    groups[provider, mode, action].append(row)
                    continue
                except (OSError, ValueError, RuntimeError) as error:
                    reason = str(error)
            review['blocked'].append(dict(name=row['name'], game=row['game'], reason=reason))

        for (provider, mode, action), games in groups.items():
            values = dict(settings, runtime_provider=provider, upgrade_skynizz_bridge=False,
                          operation_scope=None, apply_requested_presets=False, nr_runtime=None)
            try:
                if provider in ('feeder', 'vulkan-native'):
                    route = feeder_provider if provider == 'feeder' else vulkan_app
                    part = route.prepare(self.config, games, mode, action, values, engine_bridge.module(self.config))
                else:
                    part = engine_bridge.prepare(self.config, games, mode, 'repair', values, package_update=action == 'update')
            except (OSError, ValueError, RuntimeError) as error:
                review['blocked'].extend(dict(name=row['name'], game=row['game'], reason=str(error)) for row in games)
                continue
            review['blocked'].extend(part['blocked'])
            if part['rows']:
                if action == 'repair':
                    for entry in part['rows']:
                        entry['summary'] = 'Repair owned feature files; keep your saved tuning. ' + (entry.get('summary') or '')
                review['companions'].append(part)
                review['plans'].extend(part['plans'])
                review['rows'].extend(part['rows'])
        review['rows'].sort(key=lambda row: row['name'].casefold())
        review['blocked'].sort(key=lambda row: row['name'].casefold())
        return review

    def _prepare_routes(self, rows, mode, operation, adopt, visual_settings, save_defaults, scope, settings):
        """Each game on its own route (Vulkan, Feeder NR, its DLSS package), as one review.

        Returns None when every game shares one route. Otherwise the first part with
        games leads (the DLSS package part when there is one) and the other parts run
        after it as its companions; each part checks only its own games.

        Feeder games in a mixed NR + MFG install are left out, as on Windows and in
        Game Mode: Feeder brings NR only, so prepare_supported offers them separately."""
        import review_plan

        def route(row):
            name = review_plan.route(row, operation, mode, settings)
            # Adopting another tool's setup is its own reviewed choice here (Adopt / Adopt and Reinstall).
            return review_plan.package_for(row, operation, settings) if name == 'adopt' else name
        groups = {}
        for row in sorted(rows, key=lambda r: str(r.get('name', '')).casefold()):
            selected_mode = review_plan.repair_mode(row, mode) if operation == 'repair' else mode
            groups.setdefault((route(row), selected_mode), []).append(row)
        if len(groups) < 2 and all(selected_mode == mode for _, selected_mode in groups):
            return None
        if operation == 'install' and mode == 'nr-mfg':
            groups.pop(('feeder', mode), None)
        parts = []
        for (name, selected_mode), group in groups.items():
            _, provider = review_plan.step(name, operation, settings)
            part_scope = dict(scope, games=[row['game'] for row in group]) if isinstance(scope, dict) else scope
            parts.append(self.prepare(group, selected_mode, operation, adopt, visual_settings=visual_settings,
                                      save_defaults=save_defaults and not parts, scope=part_scope, _provider=provider))
        ready = [part for part in parts if part.get('rows')]
        lead = next((part for part in ready if part.get('kind') == 'engine'), ready[0] if ready else parts[0])
        others = [part for part in parts if part is not lead]
        if others:
            lead['companions'] = list(lead.get('companions') or []) + others
        for part in others:
            lead['rows'] = list(lead.get('rows', [])) + part.get('rows', [])
            lead['blocked'] = list(lead.get('blocked', [])) + part.get('blocked', [])
        return lead

    def prepare_adapt(self,rows,mode,settings):
        """Adapt to Linux: every game keeps the route Windows installed it with, whatever is selected here.

        Feeder installs take Feeder's Linux setup (always NR Only); the rest take the
        engine's adoption. A mixed library is one review: the Feeder part rides along
        as a companion that runs after the engine part."""
        import feeder_provider
        feeder=[row for row in rows if row.get('runtime_provider')=='feeder']
        others=[row for row in rows if row.get('runtime_provider')!='feeder']
        def part(subset):
            # The whole reviewed set already matched the selection; each part checks its own games.
            scope=settings.get('operation_scope')
            if not isinstance(scope,dict) or not subset:return settings
            return dict(settings,operation_scope=dict(scope,games=[row['game'] for row in subset]))
        companion=feeder_provider.prepare(self.config,feeder,'nr-only','install',part(feeder),engine_bridge.module(self.config)) if feeder else None
        if not others:return companion
        review=engine_bridge.prepare(self.config,others,mode,'install',part(others))
        if companion:
            review['companions']=[companion]
            review['rows']=review['rows']+companion.get('rows',[])
            review['blocked']=review['blocked']+companion.get('blocked',[])
        return review

    def prepare_supported(self,rows,mode,operation,adopt=False,visual_settings=None,scope=None):
        """The requested review plus separate, opt-in reviews for games that support only NR or only MFG.

        The offers follow the one rule every rtxForge review uses (review_plan.offer_groups).
        Hard blockers (anti-cheat, no executable) are never offered. Each offer is
        its own review over exactly its games, so applying it needs an explicit
        choice and its own scope; nothing is merged into the main review.
        """
        import review_plan
        review=self.prepare(rows,mode,operation,adopt,visual_settings=visual_settings,scope=scope)
        review['supported']=[]
        settings=dict(library_media.load_settings(self.config),**(visual_settings or {}))
        def planned(result):
            # Games another route of the same review already handles are planned too.
            games={(p.get('row') or {}).get('game') for p in result.get('plans',[])}-{None}
            for companion in result.get('companions') or []:games|=planned(companion)
            return games
        ready={review_plan.identity(game) for game in planned(review)}
        blocked={b.get('name'):b.get('reason','') for b in review.get('blocked',[])}
        groups=review_plan.offer_groups(operation,mode,settings.get('runtime_provider'),rows,ready,blocked)
        offered=set()
        for code,subset_mode,group in groups:
            group=[r for r in group if r.get('game') not in offered]
            if not group:continue
            values=dict(visual_settings or {},prefer_bundled_nr_only=subset_mode=='nr-only')
            try:
                supported=self.prepare(group,subset_mode,operation,adopt,visual_settings=values,
                                       scope={'kind':'selected','games':[r['game'] for r in group]})
            except (t.Refusal,ValueError,OSError):continue
            games=sorted(planned(supported))
            if not games:continue
            offered.update(games)
            review['supported'].append({'reason_code':code,'reason':review_plan.REASONS[code],'mode':subset_mode,
                                        'nr':subset_mode!='mfg-only','mfg':subset_mode!='nr-only','games':[g for g in games if g],
                                        'review':supported})
        if offered:
            names={r.get('name') for r in rows if r.get('game') in offered}
            review['blocked']=[b for b in review.get('blocked',[]) if b.get('name') not in names]
        return review

    def save_visual_defaults(self,values):
        nr=values.get('nr_strength')
        sharp=values.get('sharpening_strength')

        t.need(
            type(nr) in (int,float) and not isinstance(nr,bool) and 0.0<=float(nr)<=2.0,
            'NR strength must be between 0.0 and 2.0',
        )
        t.need(
            type(sharp) in (int,float) and not isinstance(sharp,bool) and 0.0<=float(sharp)<=1.0,
            'Sharpening strength must be between 0.0 and 1.0',
        )
        t.need(
            values.get('mfg_multiplier') == 'auto' or (type(values.get('mfg_multiplier')) is int and
            values['mfg_multiplier'] in (0,2,3,4,5,6)),
            'Invalid MFG multiplier',
        )

        preset=engine_bridge.mfg_preset(values)
        settings=library_media.load_settings(self.config)
        settings.update(
            nr_strength=round(float(nr),1),
            sharpening_strength=round(float(sharp),1),
            mfg_multiplier=values['mfg_multiplier'],
        )
        if preset:settings.update(preset)
        if 'feature_controls' in values:
            import skynizz_provider
            settings['feature_controls']=skynizz_provider.validate_controls(values['feature_controls'])
        library_media.save_settings(self.config,settings)

    def recoveries(self):
        root=storage(self.config);rows=[]
        for path in sorted((root/'batches').glob('*/batch.json'),reverse=True):
            doc=t.read_json(path)
            if doc['status']!='rolled-back':rows.append({'kind':'rollback','path':str(path),'name':'Batch '+path.parent.name,'detail':doc['status']})
        for path in sorted((root/'cleanup').glob('*/cleanup.json'),reverse=True):
            doc=t.read_json(path)
            if doc['status'] in ('complete','removing','interrupted'):rows.append({'kind':'restore-cleanup','path':str(path),'name':'Cleanup '+path.parent.name,'detail':doc['status']})
        # Install/restore runs a crash or forced shutdown left open.
        for session in operation_session.unfinished(engine_bridge.operations_root()):
            checkpoint=session.interrupted()
            name=('Interrupted: '+checkpoint['label']) if checkpoint and checkpoint.get('label') else 'Interrupted operation'
            detail=('Stopped during '+(checkpoint.get('label') or 'a game')) if checkpoint else 'Older record: which game was in progress is unknown'
            rows.append({'kind':'operation','path':str(session.root),'name':name,'detail':detail})
        return rows

    def review_recovery(self,row):
        if row['kind']=='operation':return self.review_operation(row)
        root=storage(self.config);path=t.safe(row['path']);details=[]
        if row['kind']=='rollback':
            t.need(path.is_relative_to(root/'batches'),'Invalid batch record')
            doc=t.read_json(path);t.need(doc['status']!='rolled-back','Already restored')
            for value in reversed(doc['transactions']):
                state=t.safe(value);t.need(state.is_relative_to(root/'transactions'),'Invalid transaction path')
                if not (state/'transaction.json').exists():continue
                if t.read_json(state/'transaction.json')['status'] in ('preparing','rolled-back'):continue
                view=t.rollback_transaction(state);details.append({'name':Path(view['game']).name,'detail':str(len(view['files']))+' files to restore'})
        else:details=[{'name':'Cleanup recovery','detail':str(cleanup.restore(self.config,path))+' files to restore'}]
        return {'kind':row['kind'],'path':str(path),'title':'Restore recorded changes','rows':details,'blocked':[]}

    def _operation(self,path):
        root=operation_session.canonical(engine_bridge.operations_root())
        session=operation_session.Session.load(t.safe(path))
        t.need(session.root.parent==root and session.root.name.startswith('cancel-'),'Invalid operation record')
        t.need(str(session.root) not in operation_session.LIVE and session.status in operation_session.UNFINISHED,'This operation is not interrupted')
        return session

    def review_operation(self,row):
        """Put back only the game that was in progress; games that finished keep their changes."""
        session=self._operation(row['path']);plan=session.recovery_plan(engine_bridge.steam_owned);details=[]
        if plan['checkpoint'] is None:
            details.append({'name':'Close this record','detail':'It predates per-game checkpoints, so rtxForge cannot tell which game was in progress. Nothing is restored; its copies are kept.'})
            return {'kind':'operation','path':str(session.root),'title':'Close interrupted operation','rows':details,'blocked':[],'close_only':True}
        label=plan['checkpoint'].get('label') or 'The interrupted game'
        details.append({'name':label,'detail':(str(len(plan['restore']))+' item(s) put back as they were before this run' if plan['restore'] else 'Nothing was changed; the record is closed')})
        for entry in plan['leave']:details.append({'name':Path(entry['path']).name,'detail':'Left as it is (Steam or Wine own it)'})
        if plan['completed']:details.append({'name':str(plan['completed'])+' finished game(s)','detail':'Keep their changes'})
        return {'kind':'operation','path':str(session.root),'title':'Recover interrupted operation','rows':details,'blocked':[]}

    def review_cleanup(self):
        roots=self.libraries()
        t.need(roots,'No Steam libraries were found for cleanup.')
        items=cleanup.discover(roots,self.config)
        return {'kind':'cleanup','title':'Global DLSS 5 cleanup','items':items,'blocked':[],
                'rows':[{'name':Path(r['path']).name,'detail':r['path']} for r in items]}

    def execute(self,review):
        # Waits for the background overlay update (or another change) rather than racing it.
        import writer_gate
        with writer_gate.hold('your change'):
            return self._execute(review)

    def _execute(self,review):
        # The desktop must pass the exact in-memory review shown to the user.
        if review['kind'] == 'feature-update':
            return self._execute_feature_update(review)
        result=self._execute_one(review)
        for companion in review.get('companions') or []:
            # The other routes of the same review (another package, Feeder NR, Vulkan),
            # or the Feeder games of an Adapt to Linux.
            cancel=review.get('cancel_event')
            if cancel is not None and cancel.is_set():break
            if companion.get('rows'):
                if cancel is not None and companion.get('cancel_event') is None:companion['cancel_event']=cancel
                result=self._execute(companion) or result
        return result

    def _execute_feature_update(self, review):
        import ui
        from operation_session import Cancelled

        total = len(review['rows'])
        cancel = review.get('cancel_event')
        offset = completed = 0
        reports, failures = [], []
        for part in review['companions']:
            if cancel is not None and cancel.is_set():
                break
            count = len(part['rows'])
            part['cancel_event'] = cancel
            try:
                with ui.batch_progress(offset, count, total):
                    reports.append(str(self._execute_one(part)))
                completed += count
            except Cancelled:
                break
            except (OSError, RuntimeError, ValueError) as error:
                failures.append(str(error))
            offset += count
        if review.get('on_finalizing'):
            review['on_finalizing']()
        if failures:
            raise t.Refusal(' '.join(failures))
        if cancel is not None and cancel.is_set():
            if completed:
                raise Cancelled(f'Update cancelled. {completed} games finished before cancellation and keep their updates.')
            raise Cancelled('Changes undone.')
        return '\n'.join(reports)

    def _execute_one(self,review):
        kind=review['kind']
        if kind=='vulkan-native':
            import vulkan_app
            return vulkan_app.execute(review)
        if kind=='adoption':
            import package_adoption
            return package_adoption.execute(review)
        if kind=='feeder':
            import feeder_provider
            return feeder_provider.execute(review)
        if kind=='engine':
            result=engine_bridge.execute(review)
            if review.get('save_defaults'):self.save_visual_defaults(review['save_defaults'])
            return result
        if kind=='batch':return str(app.apply_batch(self.config,review['plans']))
        if kind=='cleanup':return str(cleanup.apply(self.config,review['items']))
        if kind=='restore-cleanup':cleanup.restore(self.config,Path(review['path']),True);return review['path']
        if kind=='operation':
            session=self._operation(review['path'])
            if review.get('close_only'):session.close('closed')
            else:session.recover(engine_bridge.steam_owned)
            return str(session.root)
        t.need(kind=='rollback','Unknown action')
        args=app.parser().parse_args(['rollback','--batch',review['path'],'--apply','--confirm','ROLLBACK'])
        app.rollback(args,self.config);return review['path']


def friendly(message):
    return (message.replace('No ownership record; no broad cleanup is performed','No install record found. RTXForge cannot safely identify which files to remove.')
            .replace('Competing/unowned graphics file:','Another graphics tool uses:')
            .replace('Unowned replacement:','An existing file needs identification:')
            .replace('Owned binary drift:','An installed file changed:')
            .replace('Changed owned file:','An installed file changed:')
            .replace('provide manifest or explicitly adopt recognized files','enable “Recognize previous installs” in Settings if this is OptiScaler'))
