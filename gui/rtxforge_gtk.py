#!/usr/bin/env python3
"""Native GNOME poster library. All engine work is serialized off the GTK thread."""
from pathlib import Path
import sys,threading,time,traceback,argparse,datetime,colorsys
from collections import Counter
from types import SimpleNamespace
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'scripts'))
APP_VERSION=(ROOT/'VERSION').read_text(encoding='utf-8').strip() if (ROOT/'VERSION').exists() else 'dev'
import gi
gi.require_version('Gtk','4.0');gi.require_version('Adw','1')
from gi.repository import Gtk,Adw,GLib,Gio,Gdk,Gsk,Graphene,Pango,GdkPixbuf,GObject
import ui,library_media,os,game_notes,ui_colors,user_messages,weakref,game_launch
from desktop_service import DesktopService
from package_browser import build_packages,show_packages
from native_shell import new_shell
from ui_scaling import ScaledContent, content_scale, SCALES
from operation_scope import operation_targets, ScopeError
import mfg_choice
import nr_addons
from step_count import StepCount
import action_labels
import overview_facts
import overview_summary
import overlay_shortcut
import breakpoints
from feature_presets import FeaturePresets

class EmbeddedDetails(Gtk.Box):
    """A Details page in the desktop stack, with the dialog content contract."""
    __gsignals__={'closed':(GObject.SignalFlags.RUN_FIRST,None,())}
    def __init__(self,owner,title):
        super().__init__(orientation=Gtk.Orientation.VERTICAL,hexpand=True,vexpand=True)
        self.owner=owner;self.title=title;self.child=None
        self.previous=owner.page_stack.get_visible_child_name()
    def get_title(self):return self.title
    def get_child(self):return self.child
    def set_child(self,child):
        if self.child is not None:self.remove(self.child)
        self.child=child
        if child is not None:self.append(child)
    def present(self,*_):
        self.owner.page_stack.add_named(self,'game-details')
        self.owner.page_stack.set_visible_child(self)
    def force_close(self):
        if self.get_parent() is self.owner.page_stack:
            self.owner.page_stack.set_visible_child_name(self.previous)
            self.owner.page_stack.remove(self)
            self.emit('closed')
    close=force_close

ACCENT_PROVIDERS={}
ACCENT_SOURCES={}
NEUTRAL_PROVIDER=None
THEME_MODE='dark'
NATIVE_PALETTE={}
COUCH_MODE='auto'


def register_brand_font():
    # Register only for this process; do not install into the user's font folders.
    import ctypes,ctypes.util
    font=ROOT/'gui/fonts/BakbakOne-Regular.ttf'
    if not font.is_file():return False
    try:
        library=ctypes.CDLL(ctypes.util.find_library('fontconfig') or 'libfontconfig.so.1')
        library.FcConfigGetCurrent.restype=ctypes.c_void_p
        library.FcConfigAppFontAddFile.argtypes=[ctypes.c_void_p,ctypes.c_char_p]
        library.FcConfigAppFontAddFile.restype=ctypes.c_int
        return bool(library.FcConfigAppFontAddFile(library.FcConfigGetCurrent(),str(font).encode()))
    except (OSError,AttributeError):return False

register_brand_font()

BRAND_IMAGES=weakref.WeakSet()
BRAND_THEME_CONNECTED=False
BRAND_TEXTURES={}


def refresh_brand_icons(*_):
    name='io.github.lrnolivia.RTXForge'
    if not Adw.StyleManager.get_default().get_dark():name+='-light'
    path=ROOT/'gui/icons/rtxforge-mark.svg'
    if 'plain' not in BRAND_TEXTURES:BRAND_TEXTURES['plain']=Gdk.Texture.new_from_filename(str(path))
    for image in list(BRAND_IMAGES):image.set_from_paintable(BRAND_TEXTURES['plain'])
    Gtk.Window.set_default_icon_name(name)
    try:
        import desktop_install
        desktop_install.refresh_launcher_icon(Adw.StyleManager.get_default().get_dark())
    except (OSError,ValueError,RuntimeError):
        # A read-only/unregistered development environment has no shell icon to update.
        pass


def start_host_helper(unit_dir,report=None):
    """Flatpak: install and start the in-game panel helper on the host; never blocks the window."""
    try:
        import flatpak_host
        flatpak_host.install_helper(unit_dir)
    except Exception as error:
        print('In-game panel helper unavailable:',error,file=sys.stderr)
        if report:report(f'In-game panel unavailable. {error}')


def make_brand_icon(size):
    """Use approved matching assets and follow the effective native appearance."""
    global BRAND_THEME_CONNECTED
    if not BRAND_THEME_CONNECTED:
        Adw.StyleManager.get_default().connect('notify::dark',refresh_brand_icons)
        BRAND_THEME_CONNECTED=True
    image=Gtk.Image(pixel_size=size)
    BRAND_IMAGES.add(image)
    refresh_brand_icons()
    return image


def neutral_palette():
    dark=Adw.StyleManager.get_default().get_dark()
    if dark and THEME_MODE=='night':
        return dict(window='#080808',view='#000000',sidebar='#101010',card='#171717',fg='#e7e7e7',popover='#181818')
    if NATIVE_PALETTE:return dict(NATIVE_PALETTE)
    return dict(window='#242424' if dark else '#f5f5f5',
                view='#1e1e1e' if dark else '#fafafa',
                sidebar='#2d2d2d' if dark else '#ebebeb',
                card='#383838' if dark else '#ffffff',
                fg='#f2f2f2' if dark else '#222222',
                popover='#303030' if dark else '#ffffff')


ACCENT_PROVIDER=None
DESKTOP_ACCENT_SOURCE='green'
DESKTOP_CUSTOM_ACCENT='#76b900'

def apply_brand_accent():
    """Set the Desktop accent for native GTK controls and rtxForge's CSS."""
    global ACCENT_PROVIDER
    if ACCENT_PROVIDER is None:
        ACCENT_PROVIDER=Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(),ACCENT_PROVIDER,Gtk.STYLE_PROVIDER_PRIORITY_USER+1)
    from native_game_mode_appearance import system_accent
    color=system_accent() if DESKTOP_ACCENT_SOURCE=='system' else DESKTOP_CUSTOM_ACCENT if DESKTOP_ACCENT_SOURCE=='custom' else '#76b900'
    text=ui_colors.readable(color,neutral_palette()['window'])
    ink=ui_colors.readable('#102000',color)
    ACCENT_PROVIDER.load_from_data((f':root {{ --accent-bg-color: {color}; --accent-color: {text}; --accent-fg-color: {ink}; }}'
                                    f'@define-color accent_bg_color {color}; @define-color accent_color {text}; @define-color accent_fg_color {ink};'
                                    # Windows segmented control: the checked segment carries a 16x3 accent pill.
                                    '.library-filter-group button:checked, button.view-action:checked,'
                                    '.sticky-mode-selector toggle:checked, .mode-selector toggle:checked, .mfg-control toggle:checked {'
                                    ' background-image: linear-gradient(@accent_bg_color, @accent_bg_color); background-size: 16px 3px;'
                                    ' background-position: 50% 100%; background-repeat: no-repeat; }').encode())


def apply_neutral_palette():
    global NEUTRAL_PROVIDER
    if NEUTRAL_PROVIDER is None:
        NEUTRAL_PROVIDER=Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(),NEUTRAL_PROVIDER,Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION+2)
    # Remove our previous Night definitions before reading native Adwaita roles.
    NEUTRAL_PROVIDER.load_from_data(b'')
    probe=Gtk.Label().get_style_context()
    for role in ('window','view','sidebar','card','popover'):
        found,color=probe.lookup_color(role+'_bg_color')
        if found:
            background=NATIVE_PALETTE.get('window','#242424')
            channels=(color.red,color.green,color.blue)
            NATIVE_PALETTE[role]='#'+''.join(f'{round(c*255*color.alpha+int(background[1+i*2:3+i*2],16)*(1-color.alpha)):02x}' for i,c in enumerate(channels))
    found,color=probe.lookup_color('window_fg_color')
    if found:NATIVE_PALETTE['fg']='#'+''.join(f'{round(c*255):02x}' for c in (color.red,color.green,color.blue))
    palette=neutral_palette()
    names={'window_bg_color':'window','view_bg_color':'view','sidebar_bg_color':'sidebar',
           'card_bg_color':'card','dialog_bg_color':'window','popover_bg_color':'popover',
           'window_fg_color':'fg','view_fg_color':'fg','sidebar_fg_color':'fg','card_fg_color':'fg','dialog_fg_color':'fg','popover_fg_color':'fg',
           'headerbar_bg_color':'window','headerbar_fg_color':'fg','headerbar_backdrop_color':'window',
           'secondary_sidebar_bg_color':'sidebar','secondary_sidebar_fg_color':'fg'}
    theme_css=''.join(f'@define-color {name} {palette[value]};' for name,value in names.items()) if THEME_MODE=='night' else ''
    apply_brand_accent()
    if THEME_MODE!='night':theme_css+='columnview.library-column-view header { background: mix(@sidebar_bg_color,black,0.12); }'
    theme_css+='list.boxed-list, list.content, list.boxed-list-separate > row, .card { box-shadow: 0 0 0 1px alpha(black,0.03), 0 1px 3px 1px alpha(black,0.07), 0 2px 6px 2px alpha(black,0.03); }'
    theme_css+='\n    button.bulk-remove { border: 1px solid alpha(currentColor,0.18); }\n    .library-selection-tools button, button.view-action, \n    button.game-details, .library-column-actions button,\n    .progress-inline-cancel {\n        border: 1px solid alpha(@window_fg_color,0.035);\n    }\n    '
    if THEME_MODE=='night':
        theme_css+='@define-color forge_shell_bg #000000; @define-color forge_layer_bg #121212;'
        theme_css+='@define-color forge_top_bg #000000; @define-color forge_lower_bg #181818; @define-color forge_library_card_a #222222; @define-color forge_library_card_b #262626; @define-color forge_panel_bg #171717;'
        theme_css+='''
        .bulk-remove { background: #352828; color: #ffaaa3; border: 1px solid alpha(#ffaaa3,0.18); }
        .bulk-remove:hover { background: #473030; }
        .library-selection-tools button, button.view-action, .control-pod button,
        .game-card:not(.selected) .game-details { background: #303030; border: 1px solid alpha(white,0.10); color: @window_fg_color; }
        .library-selection-tools button:hover, button.view-action:hover, .control-pod button:hover,
        .game-card:not(.selected) .game-details:hover { background: #3b3b3b; }
        '''
    elif Adw.StyleManager.get_default().get_dark():
        theme_css+='@define-color forge_library_card_a mix(@window_bg_color,@window_fg_color,0.06); @define-color forge_library_card_b mix(@window_bg_color,@window_fg_color,0.09); @define-color forge_panel_bg alpha(@window_fg_color,0.08); @define-color forge_library_list_hover mix(@window_bg_color,@window_fg_color,0.12);'
    else:
        theme_css+="""
        @define-color forge_shell_bg #f3f3f3;
        @define-color forge_layer_bg #fafafa;
        @define-color forge_lower_bg @window_bg_color;
        @define-color forge_library_card_a @card_bg_color;
        @define-color forge_library_card_b mix(@card_bg_color,@sidebar_bg_color,0.2);
        @define-color forge_library_card_hover #e2e2e2;
        @define-color forge_library_list_hover #e2e2e2;
        @define-color forge_panel_bg @card_bg_color;
        @define-color accent_color #437500;
        :root { --accent-color: #437500; }
        .game-card { box-shadow: 0 1px 3px alpha(black,0.06), 0 0 8px alpha(black,0.035); }
        .game-card .card-footer { background: alpha(black,0.025); }
        .game-card:not(.selected) .game-details { background: alpha(black,0.055); }
        .game-card:not(.selected) .game-details:hover { background: alpha(black,0.085); }
        .game-banner .game-banner-title { text-shadow: none; }
        .game-detail-meta, .game-detail-summary { color: #414141; text-shadow: none; }
        .library-test-pill.test-untested { background: #e6e6e6; color: #795000; }
        .library-test-pill.test-untested .library-pill-text,
        .library-test-pill.test-untested .library-pill-icon { color: #795000; }
        .library-test-pill.test-tested, .library-test-pill.pill-working { background: #dce9cf; color: #315b15; }
        .library-test-pill.test-tested .library-pill-text,
        .library-test-pill.test-tested .library-pill-icon { color: inherit; }
        .library-test-pill.pill-issue { background: #f1d8d5; color: #922d25; }
        .library-test-pill.pill-na { background: #dddddd; color: #4a4a4a; }
        .library-test-pill.pill-na .library-pill-icon, .library-test-pill.pill-na .library-pill-text { color: inherit; }
        list.boxed-list, list.content, list.boxed-list-separate > row, .card {
            box-shadow: 0 0 0 1px alpha(black,0.015), 0 1px 3px 1px alpha(black,0.035), 0 2px 6px 2px alpha(black,0.015);
        }
        floating-sheet > sheet { box-shadow: 0 0 14px 2px alpha(black,0.015), 0 0 5px 2px alpha(black,0.05), 0 0 0 1px alpha(black,0.025); }
        .operation-bubble { box-shadow: 0 5px 18px alpha(black,0.16); }
        .selection-count-pill { box-shadow: 0 1px 3px alpha(black,0.10); }
        .bulk-remove { color: #9b3028; }
        .library-list-chip.active, .library-list-status-dot.installed { color: #437500; }
        .operation-complete, .operation-bubble .operation-complete { color: #376b18; }
        .operation-done .icon { color: @accent_color; }
        .operation-bubble .operation-error { color: #a02d25; }
        .eyebrow { color: #437500; }
        .game-banner-title { text-shadow: none; }
        .done-title { color: #376b18; }
        .job-title { color: @window_fg_color; }
        .library-column-actions button:hover { background: #d4d4d4; color: #222222; }
        """
    theme_css+='''
    .linked button, spinbutton button, .control-pod spinbutton button { border-color: transparent; box-shadow: none; }
    button.view-action:checked { background: alpha(@window_fg_color,0.24); color: @window_fg_color; }
    .game-notes { border-radius: 12px; padding: 14px; background: @view_bg_color; border: 1px solid alpha(@window_fg_color,0.15); }
    .game-notes text { background: transparent; color: @window_fg_color; }
    .library-status-primary { background: alpha(black,0.16); padding: 0; border-radius: 99px; }
    '''
    if not Adw.StyleManager.get_default().get_dark():
        theme_css+='button.forge-primary, button.suggested-action { background: mix(@window_bg_color,@accent_bg_color,0.24); color: @accent_color; } button.forge-primary label, button.suggested-action label, button.forge-primary image, button.suggested-action image { color: @accent_color; }'
        theme_css+='button.forge-primary:disabled, button.suggested-action:disabled { background: alpha(@window_fg_color,0.08); } button.forge-primary:disabled label, button.forge-primary:disabled image, button.suggested-action:disabled label, button.suggested-action:disabled image { color: alpha(@window_fg_color,0.45); }'
    NEUTRAL_PROVIDER.load_from_data(theme_css.encode())
    sources=list(ACCENT_SOURCES.values())
    for provider in ACCENT_PROVIDERS.values():
        Gtk.StyleContext.remove_provider_for_display(Gdk.Display.get_default(),provider)
    ACCENT_PROVIDERS.clear()
    for path,color in sources:artwork_accent(path,color)



def gamescope_session():
    """Return True for Steam Gaming Mode / gamescope-session."""

    if COUCH_MODE!='auto':return COUCH_MODE=='couch'
    desktop=' '.join(
        os.environ.get(key,'')
        for key in (
            'XDG_CURRENT_DESKTOP',
            'XDG_SESSION_DESKTOP',
            'DESKTOP_SESSION',
        )
    ).casefold()

    return (
        'gamescope' in desktop
        or os.environ.get('SteamGamepadUI','')=='1'
        or os.environ.get('STEAM_GAMEPADUI','')=='1'
    )


class GameModeChoice(Gtk.Box):
    """Popup-free replacement for Gtk.DropDown in Gamescope."""

    selected=GObject.Property(
        type=int,
        default=0,
    )

    def __init__(self,strings):
        super().__init__(
            spacing=0,
            valign=Gtk.Align.CENTER,
        )

        self.items=[
            str(item)
            for item in strings
        ]

        self.add_css_class(
            'linked'
        )

        previous=Gtk.Button(
            icon_name='go-previous-symbolic',
        )
        previous.set_tooltip_text(
            'Previous option'
        )

        self.value_label=Gtk.Label(
            xalign=0.5,
        )
        # As wide as the longest option, with room either side, so a long
        # name never presses against the arrows or changes width while cycling.
        self.value_label.set_size_request(
            72,
            -1,
        )
        self.value_label.set_width_chars(
            max((len(item) for item in self.items),default=1)
        )
        self.value_label.set_margin_start(12)
        self.value_label.set_margin_end(12)

        following=Gtk.Button(
            icon_name='go-next-symbolic',
        )
        following.set_tooltip_text(
            'Next option'
        )

        previous.connect(
            'clicked',
            lambda *_:self._move(-1),
        )

        following.connect(
            'clicked',
            lambda *_:self._move(1),
        )

        self.append(previous)
        self.append(self.value_label)
        self.append(following)

        self.connect(
            'notify::selected',
            lambda *_:self._sync(),
        )

        self._sync()

    def _sync(self):
        if not self.items:
            self.value_label.set_text('')
            return

        index=max(
            0,
            min(
                len(self.items)-1,
                int(self.props.selected),
            ),
        )

        self.value_label.set_text(
            self.items[index]
        )

    def _move(self,delta):
        if not self.items:
            return

        self.set_selected(
            (
                self.get_selected()+delta
            ) % len(self.items)
        )

    def get_selected(self):
        return int(
            self.props.selected
        )

    def set_selected(self,index):
        if not self.items:
            index=0
        else:
            index=max(
                0,
                min(
                    len(self.items)-1,
                    int(index),
                ),
            )

        if self.props.selected!=index:
            self.props.selected=index
        else:
            self._sync()


class GameModeComboRow(Adw.ActionRow):
    """Popup-free Adw.ComboRow equivalent for Gamescope."""

    selected=GObject.Property(type=int,default=0)

    def __init__(
        self,
        *,
        title,
        model,
        selected=0,
        **kwargs,
    ):
        super().__init__(
            title=title,
            **kwargs,
        )

        strings=[
            model.get_string(i)
            for i in range(
                model.get_n_items()
            )
        ]

        self.choice=GameModeChoice(
            strings
        )
        self.choice.set_selected(
            selected
        )
        self.choice.set_valign(
            Gtk.Align.CENTER
        )

        self.add_suffix(
            self.choice
        )
        self.props.selected=self.choice.get_selected()
        self.choice.connect('notify::selected',lambda *_:setattr(self.props,'selected',self.choice.get_selected()))
        self.connect('notify::selected',lambda *_:self.choice.set_selected(self.props.selected))

    def get_selected(self):
        return self.choice.get_selected()

    def set_selected(self,index):
        self.choice.set_selected(index)


def caution_image(size):
    # Safety warnings are bundled, independent of icon themes and optional action glyphs.
    pix=GdkPixbuf.Pixbuf.new_from_file_at_scale(str(Path(__file__).parent/'icons'/'rtxforge-caution.svg'),size,size,True)
    return Gtk.Image(paintable=Gdk.Texture.new_for_pixbuf(pix),pixel_size=size)

def safe_dropdown(strings):
    if gamescope_session():
        return GameModeChoice(strings)

    return Gtk.DropDown.new_from_strings(
        strings
    )


def safe_combo_row(**kwargs):
    if gamescope_session():
        return GameModeComboRow(
            **kwargs
        )

    return Adw.ComboRow(
        **kwargs
    )
def accent_source(game):
    """The artwork an accent is read from; the Windows build uses the same order."""
    return game.get('poster') or game.get('capsule') or game.get('hero')


def artwork_pixels(path,size=64):
    """RGBA samples of artwork scaled to size × size."""
    pix=GdkPixbuf.Pixbuf.new_from_file_at_scale(path,size,size,False)
    if not pix.get_has_alpha():pix=pix.add_alpha(False,0,0,0)
    data=pix.get_pixels();stride=pix.get_rowstride()
    return [tuple(data[y*stride+x*4:y*stride+x*4+4]) for y in range(pix.get_height()) for x in range(pix.get_width())]


SIGNATURES={}


def artwork_signature(path):
    """Cached signature accent of an artwork file (None for greyscale art)."""
    try:key=(str(path),os.stat(path).st_mtime_ns)
    except OSError:key=(str(path),None)
    if key not in SIGNATURES:SIGNATURES[key]=ui_colors.signature_color(artwork_pixels(path))
    return SIGNATURES[key]


def artwork_accent(path,color=None,muted=False):
    # A custom accent always wins; otherwise the artwork's signature color,
    # chosen perceptually (OKLab), or a light neutral for greyscale art.
    color=color or artwork_signature(path) or ui_colors.NO_ARTWORK

    if muted:
        rgb=[int(color[i:i+2],16)/255 for i in (1,3,5)]
        h,s,v=colorsys.rgb_to_hsv(*rgb)
        color='#%02x%02x%02x'%tuple(round(c*255) for c in colorsys.hsv_to_rgb(h,s*0.1,v))

    try:
        raw=color.lstrip('#')

        cr=int(raw[0:2],16)/255
        cg=int(raw[2:4],16)/255
        cb=int(raw[4:6],16)/255

        fh,fs,fv=colorsys.rgb_to_hsv(
            cr,
            cg,
            cb,
        )

        luminance=(
            0.2126*cr
            + 0.7152*cg
            + 0.0722*cb
        )

        if luminance>=0.48:
            fr,fg,fb=colorsys.hsv_to_rgb(
                fh,
                max(
                    0.55,
                    min(
                        1.0,
                        fs*1.05,
                    ),
                ),
                0.20,
            )

            accent_fg='#%02x%02x%02x'%(
                round(fr*255),
                round(fg*255),
                round(fb*255),
            )
        else:
            accent_fg='#ffffff'

        # Selected card controls/checkmarks always use a darker version
        # of the SAME game hue, never plain white.
        dr,dg,db=colorsys.hsv_to_rgb(
            fh,
            max(
                0.78,
                min(
                    1.0,
                    fs*1.12,
                ),
            ),
            max(
                0.20,
                min(
                    0.34,
                    fv*0.42,
                ),
            ),
        )

        if fs < 0.08:
            # Achromatic accents have no meaningful hue: keep contrast neutral.
            fr=fg=fb=0.20
            accent_fg='#333333' if luminance>=0.48 else '#ffffff'
            dr=dg=db=min(0.34,max(0.20,fv*0.42))

        accent_dark='#%02x%02x%02x'%(
            round(dr*255),
            round(dg*255),
            round(db*255),
        )

    except Exception:
        accent_fg='#ffffff'
        accent_dark='#181818'

    palette=neutral_palette()
    nav_accent=ui_colors.readable(color,ui_colors.mix(color,palette['sidebar'],0.10))
    accent_shadow=ui_colors.readable(accent_dark,color)
    accent_fg=ui_colors.readable(accent_fg,color)
    accent_dark=ui_colors.readable(accent_dark,color)
    button_fg=ui_colors.readable(accent_dark,ui_colors.mix('#ffffff',color,0.44))
    selected_title=ui_colors.mix('#ffffff',color,0.88) if sum(int(accent_dark[i:i+2],16) for i in (1,3,5))>600 else accent_dark
    source_bg=ui_colors.mix('#ffffff',color,0.26)
    source_fg=ui_colors.readable(accent_shadow,source_bg)
    hero_accent=ui_colors.vibrant_readable(color,palette['window'],3.0)

    name='art-'+color[1:]
    # A grey accent (no artwork yet) would make the primary action look
    # disabled; it keeps the brand green instead.
    rgb=[int(color[i:i+2],16) for i in (1,3,5)]
    neutral=max(rgb)-min(rgb)<24
    install_bg,install_fg=('#76b900','#173000') if neutral else (color,accent_dark)

    ACCENT_SOURCES[name]=(path,color)
    if name not in ACCENT_PROVIDERS:
        provider=Gtk.CssProvider()

        provider.load_from_data((
            f'.review-game.{name} .review-bezel {{ border-color: {color}; }} '
            f'.extras-row.{name} .extras-art {{ border-color: {color}; }} '
            f'.{name} button.hero-install {{ background: {install_bg}; color: {install_fg}; }} '
            f'.{name} button.hero-install:hover {{ background: mix({install_bg},white,0.08); }} '
            f'.{name} button.hero-install:disabled {{ background: alpha(@window_fg_color,0.08); color: alpha(@window_fg_color,0.45); }} '
            f'.artwork-editor.{name} .artwork-preview {{ border-color: {color}; }} '
            f'.review-game.{name} .review-badge {{ color: {ui_colors.readable(color,palette["card"])}; background: {ui_colors.mix(color,palette["card"],0.10)}; }} '
            f'row.split-render-game.{name}:hover {{ background: mix(@card_bg_color,{color},0.15); }} '
            f'row.split-render-game.{name}.game-selected {{ background: {color}; color: {accent_dark}; }} '
            f'row.split-render-game.{name}.game-selected label {{ color: {accent_dark}; }} '
            f'row.split-render-game.{name} check:checked {{ background: alpha(white,0.72); color: {ui_colors.readable(color,ui_colors.mix("#ffffff",color,0.72))}; border-color: transparent; }} '
            f'columnview row.{name}.game-selected {{ background: {color}; color: {accent_dark}; }} '
            f'columnview row.{name}.game-selected label, columnview row.{name}.game-selected .library-pill-icon {{ color: {accent_dark}; }} '
            f'columnview row.{name}.game-selected .library-source-pill {{ background: {source_bg}; }} '
            f'columnview row.{name}.game-selected .library-test-pill, columnview row.{name}.game-selected .library-list-chip {{ background: alpha(black,0.16); color: {accent_dark}; border-color: transparent; }} '
            f'columnview row.{name}.game-selected .library-list-status-dot.installed {{ color: #76b900; }} '
            f'columnview row.{name}.game-selected .library-list-status-dot.available {{ color: #ff928c; }} '
            f'columnview row.{name} check:checked {{ background: alpha(white,0.72); color: {ui_colors.readable(color,ui_colors.mix("#ffffff",color,0.72))}; border-color: transparent; }} '
            # Poster / Wide Capsule selection border.
            f'.game-card.{name}.selected {{ '
            f'background: {color}; '
            f'border-color: transparent; '
            f'box-shadow: none; '
            f'}} '

            f'.game-card.{name}.selected .library-source-pill {{ background: {source_bg}; color: {source_fg}; }} '
            f'.game-card.{name}.selected .library-source-pill .library-pill-icon, '
            f'.game-card.{name}.selected .library-source-pill .library-pill-text {{ color: {source_fg}; }} '

            f'.game-card.{name}.selected .library-test-pill {{ '
            f'background: alpha({accent_shadow},0.94); '
            f'border-color: transparent; '
            f'box-shadow: none; '
            f'color: white; '
            f'}} '

            f'.game-card.{name}.selected .library-test-pill .library-pill-text, '
            f'.game-card.{name}.selected .library-test-pill .library-pill-icon {{ '
            f'color: white; '
            f'}} '

            # As on Windows (GameItem.CardRing): the card's own ring turns accent only
            # when selected; hover and keyboard focus ring the artwork instead.
            f'.game-card.{name}.selected {{ '
            f'border-color: {color}; '
            f'}} '

            # Gtk.ColumnView: accent stays inside the Game and
            # Actions cells. The row itself never gets an accent border.
            f'.library-column-game.{name} '
            f'.library-column-art.selected-art {{ '
            f'border-color: {color}; '
            f'box-shadow: none; '
            f'}} '

            f'.library-column-game.{name}:hover '
            f'.library-column-art {{ '
            f'border-color: alpha({color},0.68); '
            f'}} '

            f'.library-column-actions.{name}.selected-actions button {{ '
            f'background: {color}; '
            f'color: {accent_dark}; '
            f'border-color: transparent; '
            f'box-shadow: none; '
            f'}} '

            f'.library-column-actions.{name}.selected-actions button label, '
            f'.library-column-actions.{name}.selected-actions button image {{ '
            f'color: {accent_dark}; '
            f'}} '

            # Checked indicators use accent background + dark same-hue glyph.
            f'.{name} check:checked {{ '
            f'background: {color}; '
            f'color: {accent_dark}; '
            f'border-color: {color}; '
            f'}} '

            # Poster / Wide Capsule Details button is neutral at rest;
            # it becomes accent-filled only while the card is selected.
            f'.game-card.{name}.selected .gallery-artwork-frame {{ background: alpha(white,0.44); }} '
            f'.game-card.{name}:hover .gallery-artwork-ring, .game-card.{name}:focus-within .gallery-artwork-ring {{ border-width: 3px; border-color: {color}; }} '
            f'.game-card.{name}.selected .gallery-artwork-ring {{ border-width: 2px; border-color: mix(white,{color},0.44); }} '
            f'.game-card.{name}.selected .game-details {{ '
            f'background: alpha(white,0.44); '
            f'color: {button_fg}; '
            f'border-color: transparent; '
            f'box-shadow: none; '
            f'}} '

            f'.game-card.{name}.selected .game-details label {{ '
            f'color: {button_fg}; '
            f'font-weight: 700; '
            f'}} '

            f'.game-card.{name}:hover .card-title {{ '
            f'color: {ui_colors.readable(ui_colors.mix("#ffffff",color,0.78),palette["card"])}; '
            f'}} '

            f'.game-card.{name}.selected .card-title, '
            f'.game-card.{name}.selected:hover .card-title {{ '
            f'color: {selected_title}; '
            f'}} '

            f'columnview.library-column-view row:not(.game-selected):hover '
            f'.library-column-game.{name} .library-column-title {{ '
            f'color: {ui_colors.readable(color,palette["card"])}; '
            f'}} '

            f'columnview.library-column-view row.{name}.game-selected .library-column-title, '
            f'columnview.library-column-view row.{name}.game-selected:hover .library-column-game.{name} .library-column-title {{ '
            f'color: {accent_dark}; '
            f'}} '

            # Game Detail window keeps its accent semantics.
            f'.{name} toggle-group toggle:checked {{ '
            f'background: {color}; '
            f'color: {accent_fg}; '
            f'}} '

            f'.{name} toggle-group toggle:checked label {{ '
            f'color: {accent_fg}; '
            f'}} '

            f'.{name} .game-detail-main button.suggested-action {{ '
            f'background: {color}; '
            f'color: {accent_fg}; '
            f'}} '

            f'.{name} .game-detail-main button.suggested-action label {{ '
            f'color: {accent_fg}; '
            f'}} '

            f'.{name} .game-detail-nav row:selected {{ '
            f'background: alpha({color},0.10); '
            f'}} '

            f'.{name} .game-detail-nav row:selected label, '
            f'.{name} .game-detail-nav row:selected image {{ '
            f'color: {nav_accent}; '
            f'}} '

            f'.{name} progressbar progress {{ '
            f'background: {color}; '
            f'}} '

            f'.{name} .progress-poster-frame {{ '
            f'border-color: {color}; '
            f'}} '

            f'.{name} scale highlight {{ '
            f'background: {color}; '
            f'}} '

            # Detail/progress identity remains accent colored.
            # Library titles are neutral until hover; selected gallery
            # cards use the darker same-hue foreground above.
            f'.{name} .game-banner-title {{ color: {hero_accent}; }} '

            f'.{name} .job-title, '
            f'.{name} .eyebrow {{ '
            f'color: {color}; '
            f'}} '

            # The operation dialog's primary button follows the current game.
            f'.operation-flow.{name} headerbar button.suggested-action {{ '
            f'background: {color}; '
            f'color: {accent_fg}; '
            f'}} '

            f'.operation-flow.operation-single-game.{name} .operation-current .operation-step-number {{ '
            f'background: {color}; '
            f'color: {accent_fg}; '
            f'}} '

            f'.{name} button:focus-visible {{ '
            f'outline-color: {color}; '
            f'}}'
        ).encode())

        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(),
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION+1,
        )

        ACCENT_PROVIDERS[
            name
        ]=provider

    return name


def hero_title_background_is_light(path):
    """Estimate brightness beneath the lower-left game title area."""
    try:
        pix=GdkPixbuf.Pixbuf.new_from_file_at_scale(
            str(path),
            32,
            18,
            False,
        )

        data=pix.get_pixels()
        stride=pix.get_rowstride()
        channels=pix.get_n_channels()

        # Lower-left region, roughly where the game title lives.
        x0=0
        x1=max(1,int(pix.get_width()*0.48))
        y0=max(0,int(pix.get_height()*0.55))
        y1=pix.get_height()

        total=0.0
        count=0

        for y in range(y0,y1):
            for x in range(x0,x1):
                off=y*stride+x*channels

                r=data[off]
                g=data[off+1]
                b=data[off+2]

                # Perceived luminance rather than raw RGB average.
                total += (
                    0.2126*r +
                    0.7152*g +
                    0.0722*b
                )

                count += 1

        return bool(count and total/count >= 150)

    except Exception:
        return False


CORNER_STYLE='system'
CORNER_PROVIDER=None

def apply_corner_style(value):
    global CORNER_STYLE,CORNER_PROVIDER
    CORNER_STYLE=value if value in ('system','rounded','square') else 'system'
    if CORNER_PROVIDER is None:
        CORNER_PROVIDER=Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(),CORNER_PROVIDER,Gtk.STYLE_PROVIDER_PRIORITY_USER)
    css='.forge-desktop, .forge-desktop * { border-radius: 0; border-top-left-radius: 0; border-top-right-radius: 0; border-bottom-left-radius: 0; border-bottom-right-radius: 0; } window, dialog { --window-radius: 0px; --dialog-radius: 0px; }' if CORNER_STYLE=='square' else ''
    if CORNER_STYLE=='rounded':css='window.background { border-radius: 12px; }'
    # Game Mode navigation remains a pill, including with square cards.
    css+=' .couch-tabs, .couch-tabs .couch-tab { border-radius: 999px; border-top-left-radius: 999px; border-top-right-radius: 999px; border-bottom-left-radius: 999px; border-bottom-right-radius: 999px; }'
    CORNER_PROVIDER.load_from_data(css.encode())


class ArtworkButton(Gtk.Button):
    """Keep button input/accessibility without painting a second artwork frame."""
    def do_snapshot(self,snapshot):
        child=self.get_child()
        if child is not None:
            # The image must never occupy the frame's three-pixel band.
            # CSS borders alone paint over an already rounded image and leave
            # its antialiased edge visible through the surrounding surface.
            bounds=Graphene.Rect().init(3,3,max(0,self.get_width()-6),max(0,self.get_height()-6))
            clip=Gsk.RoundedRect()
            clip.init_from_rect(bounds,0.0 if CORNER_STYLE=="square" else 11.0)
            snapshot.push_rounded_clip(clip)
            self.snapshot_child(child,snapshot)
            snapshot.pop()


class CoverPicture(Gtk.Picture):
    # The gallery solver owns width; ignore unbounded GTK measurement probes.
    cover_width=158
    cover_ratio=2/3
    def do_get_request_mode(self):return Gtk.SizeRequestMode.CONSTANT_SIZE
    def do_measure(self, orientation, for_size):
        if orientation==Gtk.Orientation.HORIZONTAL:return (self.cover_width,self.cover_width,-1,-1)
        height=__import__('math').ceil(self.cover_width/self.cover_ratio)
        return (height,height,-1,-1)

# Final frozen Library geometry.
#
# Every List row uses exactly the same art allocation.
# Every source/test pill uses exactly the same geometry.
LIST_ART_WIDTH=96
LIST_ART_HEIGHT=45
LIST_ART_FRAME_WIDTH=100
LIST_ART_FRAME_HEIGHT=49

LIBRARY_PILL_WIDTH=78
LIBRARY_PILL_HEIGHT=20
LIBRARY_PILL_ICON_SIZE=13
LIBRARY_PILL_HPAD_START=9
LIBRARY_PILL_HPAD_END=8
LIBRARY_PILL_VPAD=4
LIBRARY_PILL_GAP=4
LIBRARY_LIST_STATUS_WIDTH=108
LIBRARY_BOTTOM_CLEARANCE=16
LIBRARY_STEAM_ICON=ROOT/'gui/icons/rtxforge-steam.svg'
LIBRARY_GHOST_TEXTURE=ROOT/'gui/icons/rtxforge-transparent-capsule.png'


def _library_icon_name(*candidates):
    display=Gdk.Display.get_default()

    if display is not None:
        try:
            theme=Gtk.IconTheme.get_for_display(
                display
            )

            for candidate in candidates:
                if (
                    candidate
                    and theme.has_icon(
                        candidate
                    )
                ):
                    return candidate
        except Exception:
            pass

    return candidates[-1]


def library_display_test_status(game):
    if (
        not game.get('installed')
        or game.get('blocked')
    ):
        return 'N/A'

    status=str(
        game.get(
            'test_record',
            {},
        ).get(
            'status',
            'Untested',
        )
    ).strip()

    # Bench is not a meaningful Library-facing status.
    if status.casefold()=='bench':
        return 'N/A'

    return status


def _size_label(size):
    size=float(size or 0)
    for unit in ('bytes','KB','MB','GB','TB'):
        if size<1024 or unit=='TB':return (f'{int(size)} {unit}' if unit=='bytes' else f'{size:.1f} {unit}')
        size/=1024


class MfgControl(Gtk.Box):
    """Multi-Frame Generation: On/Off, Auto/Custom/Dynamic, and 2×–6× ratios."""
    __gsignals__={'changed':(GObject.SignalFlags.RUN_FIRST,None,())}
    def __init__(self,values,dynamic_available=True,on_change=None,dynamic_reason=''):
        super().__init__(orientation=Gtk.Orientation.VERTICAL,spacing=16,valign=Gtk.Align.CENTER)
        self.add_css_class('mfg-control')
        self.dynamic_available=dynamic_available
        # Windows PresetControlsView: an unavailable Dynamic says why under the modes.
        self.dynamic_reason=dynamic_reason
        self._on_change=on_change
        self._syncing=False
        header=Gtk.Box(spacing=12)
        heading=label('Multi-Frame Generation','heading');heading.set_wrap(True);heading.set_hexpand(True)
        header.append(heading)
        self.switch=Gtk.Switch(valign=Gtk.Align.CENTER)
        self.switch.update_property([Gtk.AccessibleProperty.LABEL],['Multi-Frame Generation'])
        header.append(self.switch)
        self.append(header)
        self.modes=Adw.ToggleGroup(homogeneous=True)
        for index,name in enumerate(mfg_choice.MODE_NAMES):
            toggle=Adw.Toggle(name=str(index),label=name)
            if index==mfg_choice.DYNAMIC and not dynamic_available:
                toggle.set_enabled(False)
                toggle.set_tooltip(dynamic_reason or 'Not supported by this game or package')
            self.modes.add(toggle)
        self.append(self.modes)
        self.ratios=Adw.ToggleGroup(homogeneous=True)
        for ratio in mfg_choice.RATIOS:
            self.ratios.add(Adw.Toggle(name=str(ratio),label=f'{ratio}×'))
        self.append(self.ratios)
        self.caption=label('','dim-label');self.caption.set_xalign(0)
        self.append(self.caption)
        self.switch.connect('notify::active',self._changed)
        self.modes.connect('notify::active-name',self._changed)
        self.ratios.connect('notify::active-name',self._changed)
        self.set_values(values)

    def set_values(self,values):
        enabled,mode,ratio=mfg_choice.from_values(values)
        if mode==mfg_choice.DYNAMIC and not self.dynamic_available:mode=mfg_choice.CUSTOM
        self._syncing=True
        try:
            self.switch.set_active(enabled)
            self.modes.set_active_name(str(mode))
            self.ratios.set_active_name(str(ratio))
        finally:
            self._syncing=False
        self._sync()

    def values(self):
        return mfg_choice.to_values(self.switch.get_active(),int(self.modes.get_active_name() or 0),
                                    int(self.ratios.get_active_name() or 2),self.dynamic_available)

    def _sync(self):
        enabled=self.switch.get_active();mode=int(self.modes.get_active_name() or 0)
        self.modes.set_sensitive(enabled)
        self.ratios.set_visible(enabled and mode!=mfg_choice.AUTO)
        caption=('Off' if not enabled else
                 'Follows the game\'s own frame generation setting' if mode==mfg_choice.AUTO else
                 'Fixed ratio' if mode==mfg_choice.CUSTOM else
                 'Maximum ratio · only where the game and driver support it')
        self.caption.set_text(caption+('\n'+self.dynamic_reason if enabled and self.dynamic_reason else ''))

    def _changed(self,*_):
        if self._syncing:return
        self._sync()
        if self._on_change:self._on_change()
        self.emit('changed')


class LibraryPill(Gtk.Box):
    """One exact source/test pill geometry everywhere."""

    def __init__(
        self,
        kind='source',
    ):
        super().__init__(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=0,
            halign=Gtk.Align.START,
            valign=Gtk.Align.CENTER,
            hexpand=False,
            vexpand=False,
        )

        self.kind=kind
        self._fixed_width=LIBRARY_PILL_WIDTH

        self.add_css_class(
            'library-meta-pill'
        )

        content=Gtk.Box(
            spacing=LIBRARY_PILL_GAP,
            halign=Gtk.Align.START,
            valign=Gtk.Align.CENTER,
            hexpand=True,
        )

        content.set_margin_start(
            LIBRARY_PILL_HPAD_START
        )
        content.set_margin_end(
            LIBRARY_PILL_HPAD_END
        )
        content.set_margin_top(
            LIBRARY_PILL_VPAD
        )
        content.set_margin_bottom(
            LIBRARY_PILL_VPAD
        )

        self._icon=Gtk.Image()
        self._icon.set_pixel_size(
            LIBRARY_PILL_ICON_SIZE
        )
        self._icon.set_halign(
            Gtk.Align.START
        )
        self._icon.set_valign(
            Gtk.Align.CENTER
        )
        self._icon.add_css_class(
            'library-pill-icon'
        )

        self._label=Gtk.Label(
            label='',
            xalign=0.0,
            single_line_mode=True,
            ellipsize=Pango.EllipsizeMode.NONE,
        )
        self._label.set_halign(
            Gtk.Align.START
        )
        self._label.set_valign(
            Gtk.Align.CENTER
        )
        self._label.set_hexpand(
            True
        )
        self._label.add_css_class(
            'library-pill-text'
        )

        content.append(
            self._icon
        )
        content.append(
            self._label
        )
        # Tiny OS mark: which rtxForge (Linux or Windows) installed the features.
        self._os=Gtk.Image(pixel_size=10,visible=False,valign=Gtk.Align.CENTER)
        self._os.add_css_class('library-pill-os')
        content.append(self._os)
        # A Windows install adapted for Linux carries both marks.
        self._os2=Gtk.Image(pixel_size=10,visible=False,valign=Gtk.Align.CENTER)
        self._os2.add_css_class('library-pill-os')
        content.append(self._os2)

        self._content=content
        self.append(
            content
        )

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.CONSTANT_SIZE

    def do_measure(
        self,
        orientation,
        for_size,
    ):
        size=(
            self._fixed_width
            if orientation==Gtk.Orientation.HORIZONTAL
            else LIBRARY_PILL_HEIGHT
        )

        return (
            size,
            size,
            -1,
            -1,
        )

    def set_fixed_width(self,width):
        self._fixed_width=max(
            1,
            int(width),
        )

        self.queue_resize()


    def set_os(self,names):
        """Show the tiny Windows and/or Linux marks (None or [] hides them)."""
        names=[names] if isinstance(names,str) else [n for n in names or [] if n in ('linux','windows')]
        for image,name in zip((self._os,self._os2),names+[None,None]):
            image.set_visible(name is not None)
            if name is not None:
                image.set_from_icon_name('rtx-os-'+name+'-symbolic')
                image.set_tooltip_text(overview_facts.os_tooltip(names))

    def _update_icon(self,text):
        value=str(
            text or ''
        ).strip().casefold()
        if self.kind=='state':
            icon={'installed':'object-select-symbolic','unsupported':'dialog-warning-symbolic','detected':'system-search-symbolic'}.get(value,'folder-download-symbolic')
            self._icon.set_from_icon_name(icon)
            return
        if self.kind=='source':
            if (
                value=='steam'
                and LIBRARY_STEAM_ICON.exists()
            ):
                try:
                    self._icon.set_pixel_size(11)
                    self._icon.set_from_icon_name('rtx-steam-symbolic')

                    return

                except Exception:
                    pass

            if value in ('linux','windows'):
                self._icon.set_pixel_size(10)
                self._icon.set_from_icon_name('rtx-os-'+value+'-symbolic')
                return
            if value=='steam':
                icon=_library_icon_name(
                    'steam-symbolic',
                    'com.valvesoftware.Steam-symbolic',
                    'applications-games-symbolic',
                )
            else:
                icon=_library_icon_name(
                    'rtx-controller-symbolic',
                    'applications-games-symbolic',
                )

        else:
            if value=='working':
                icon=_library_icon_name(
                    'object-select-symbolic',
                    'object-select-symbolic',
                )

            elif value=='untested':
                icon=_library_icon_name(
                    'applications-science-symbolic',
                    'science-symbolic',
                    'applications-games-symbolic',
                )

            elif value in (
                'problem',
                'issue',
            ):
                icon=_library_icon_name(
                    'alarm-symbolic',
                    'dialog-error-symbolic',
                    'dialog-warning-symbolic',
                )

            elif value in (
                'bench',
                'n/a',
            ):
                icon=_library_icon_name(
                    'list-remove-symbolic',
                    'window-minimize-symbolic',
                )

            else:
                icon=_library_icon_name(
                    'list-remove-symbolic',
                    'window-minimize-symbolic',
                )

        self._icon.set_from_icon_name(
            icon
        )


    def set_text(self,text):
        raw=str(
            text or ''
        )

        value=raw.strip().casefold()

        self._update_icon(
            raw
        )

        if self.kind=='source':
            display={
                'steam':'STEAM',
                'non-steam':'OTHER',
                'non steam':'OTHER',
                'nonsteam':'OTHER',
            }.get(
                value,
                raw.upper(),
            )

        else:
            display={
                'working':'WORKS',
                'untested':'UNTESTED',
                'problem':'ISSUE',
                'issue':'ISSUE',
                'bench':'N/A',
                'n/a':'N/A',
            }.get(
                value,
                raw.upper(),
            )

            for css_class in (
                'pill-working',
                'pill-untested',
                'pill-issue',
                'pill-bench',
                'pill-na',
            ):
                self.remove_css_class(
                    css_class
                )

            state_class={
                'working':'pill-working',
                'untested':'pill-untested',
                'problem':'pill-issue',
                'issue':'pill-issue',
                'bench':'pill-na',
                'n/a':'pill-na',
            }.get(
                value
            )

            if state_class:
                self.add_css_class(
                    state_class
                )

        self._label.set_text(
            display
        )

    def set_label(self,text):
        self.set_text(
            text
        )

    def get_text(self):
        return self._label.get_text()

    # Compatibility with the Gtk.Label configuration currently used
    # by the frozen Library code. Geometry remains owned HERE.
    def set_wrap(self,value):
        self._label.set_wrap(
            bool(value)
        )

    def set_lines(self,value):
        self._label.set_lines(
            int(value)
        )

    def set_single_line_mode(self,value):
        self._label.set_single_line_mode(
            bool(value)
        )

    def set_ellipsize(self,value):
        # Library pills use deliberately short display labels.
        # Never sacrifice them to ellipsis.
        self._label.set_ellipsize(
            Pango.EllipsizeMode.NONE
        )

    def set_xalign(self,value):
        # Pills are intentionally always left aligned.
        self._label.set_xalign(
            0.0
        )

    def set_width_chars(self,value):
        # Fixed outer measurement owns width.
        return

    def set_max_width_chars(self,value):
        # Fixed outer measurement owns width.
        return


def poster_art_path(game):
    """Never crop a hero or capsule into a poster slot."""
    path=game.get('poster')
    if not path or not Path(path).is_file():return None
    if path in (game.get('hero'),game.get('capsule')):return None
    try:
        _,width,height=GdkPixbuf.Pixbuf.get_file_info(str(path))
        if not height or not 0.45<=width/height<=0.85:return None
    except Exception:return None
    return path

def capsule_art_path(game):
    """A capsule slot accepts only capsule artwork, never another art role."""
    path=game.get('capsule')
    if not path or not Path(path).is_file():return None
    if path in (game.get('hero'),game.get('poster')):return None
    try:
        _,width,height=GdkPixbuf.Pixbuf.get_file_info(str(path))
        if not height or not 1.6<=width/height<=2.6:return None
    except Exception:return None
    return path

class FixedArtworkPicture(Gtk.Picture):
    def __init__(self,width,height):
        self.art_width=width;self.art_height=height
        super().__init__(content_fit=Gtk.ContentFit.COVER,can_shrink=True)
    def do_get_request_mode(self):return Gtk.SizeRequestMode.CONSTANT_SIZE
    def do_measure(self,orientation,for_size):
        size=self.art_width if orientation==Gtk.Orientation.HORIZONTAL else self.art_height
        return size,size,-1,-1

class ListArtworkPicture(Gtk.Picture):
    """List thumbnails have constant geometry, independent of column allocation."""
    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.CONSTANT_SIZE

    def do_measure(self,orientation,for_size):
        size=LIST_ART_WIDTH if orientation==Gtk.Orientation.HORIZONTAL else LIST_ART_HEIGHT
        return size,size,-1,-1


class ListArtwork(Gtk.Overlay):
    """Single authoritative List artwork widget."""

    def __init__(self):
        super().__init__(
            width_request=LIST_ART_FRAME_WIDTH,
            height_request=LIST_ART_FRAME_HEIGHT,
        )

        self.add_css_class(
            'library-column-art'
        )
        self.add_css_class(
            'list-artwork'
        )

        self.set_size_request(
            LIST_ART_FRAME_WIDTH,
            LIST_ART_FRAME_HEIGHT,
        )
        self.set_halign(
            Gtk.Align.CENTER
        )
        self.set_valign(
            Gtk.Align.CENTER
        )
        self.set_hexpand(
            False
        )
        self.set_vexpand(
            False
        )
        self.set_overflow(
            Gtk.Overflow.HIDDEN
        )

        self.picture=ListArtworkPicture(
            content_fit=Gtk.ContentFit.COVER,
            can_shrink=True,
        )
        self.picture.add_css_class(
            'list-artwork-picture'
        )
        self.picture.set_size_request(
            LIST_ART_WIDTH,
            LIST_ART_HEIGHT,
        )
        self.picture.set_halign(
            Gtk.Align.CENTER
        )
        self.picture.set_valign(
            Gtk.Align.CENTER
        )
        self.picture.set_hexpand(
            False
        )
        self.picture.set_vexpand(
            False
        )
        self.picture.set_overflow(
            Gtk.Overflow.HIDDEN
        )

        self.button=Gtk.Button(
            child=self.picture
        )
        self.button.add_css_class(
            'flat'
        )
        self.button.add_css_class(
            'list-artwork-button'
        )
        self.button.set_has_frame(
            False
        )
        self.button.set_size_request(
            LIST_ART_WIDTH,
            LIST_ART_HEIGHT,
        )
        self.button.set_halign(
            Gtk.Align.CENTER
        )
        self.button.set_valign(
            Gtk.Align.CENTER
        )
        self.button.set_hexpand(
            False
        )
        self.button.set_vexpand(
            False
        )
        self.button.set_overflow(
            Gtk.Overflow.HIDDEN
        )

        self.set_child(
            self.button
        )

        self.fallback=Gtk.CenterBox(
            width_request=LIST_ART_WIDTH,
            height_request=LIST_ART_HEIGHT,
            hexpand=False,
            vexpand=False,
        )
        self.fallback.add_css_class(
            'list-artwork-fallback'
        )
        self.fallback.set_size_request(
            LIST_ART_WIDTH,
            LIST_ART_HEIGHT,
        )
        self.fallback.set_halign(
            Gtk.Align.CENTER
        )
        self.fallback.set_valign(
            Gtk.Align.CENTER
        )

        self.ghost_icon=Gtk.Image.new_from_icon_name(
            'applications-games-symbolic'
        )
        self.ghost_icon.set_pixel_size(
            18
        )
        self.ghost_icon.add_css_class(
            'library-ghost-icon'
        )

        self.fallback.set_center_widget(
            self.ghost_icon
        )

        self.add_overlay(
            self.fallback
        )
        self.set_measure_overlay(
            self.fallback,
            False,
        )

        self.set_artwork(
            None
        )


    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.CONSTANT_SIZE


    def do_measure(
        self,
        orientation,
        for_size,
    ):
        size=(
            LIST_ART_FRAME_WIDTH
            if orientation==Gtk.Orientation.HORIZONTAL
            else LIST_ART_FRAME_HEIGHT
        )

        return (
            size,
            size,
            -1,
            -1,
        )


    def set_artwork(self,path):
        missing=True
        texture=None

        if path:
            try:
                texture=Gdk.Texture.new_from_filename(
                    str(path)
                )
                missing=False
            except Exception:
                texture=None

        if texture is None:
            try:
                texture=Gdk.Texture.new_from_filename(
                    str(
                        LIBRARY_GHOST_TEXTURE
                    )
                )
            except Exception:
                texture=None

        self.picture.set_paintable(
            texture
        )

        self.fallback.set_visible(
            missing
        )


    def set_selected(self,selected):
        if selected:
            self.add_css_class(
                'selected-art'
            )
        else:
            self.remove_css_class(
                'selected-art'
            )


class FixedLibraryCard(Gtk.Box):
    fixed_width=1
    fixed_height=1

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.CONSTANT_SIZE

    def do_measure(self,orientation,for_size):
        size=(
            max(1,int(self.fixed_width))
            if orientation==Gtk.Orientation.HORIZONTAL
            else max(1,int(self.fixed_height))
        )

        return (
            size,
            size,
            -1,
            -1,
        )


class SoftBackdropPicture(Gtk.Picture):
    def do_snapshot(self,snapshot):
        snapshot.push_blur(5.0)
        Gtk.Picture.do_snapshot(self,snapshot)
        snapshot.pop()
        grain=Gdk.RGBA();grain.parse('rgba(255,255,255,0.025)')
        width=self.get_width();height=self.get_height()
        for index in range(400):
            x=(index*73+19)%max(1,width);y=(index*137+11)%max(1,height)
            snapshot.append_color(grain,Graphene.Rect().init(x,y,1,1))

class HeroPicture(Gtk.Picture):
    def do_snapshot(self,snapshot):
        Gtk.Picture.do_snapshot(self,snapshot)
        height=self.get_height();width=self.get_width()
        for band in range(16):
            fraction=(band+1)/16
            rect=Graphene.Rect().init(0,height*(0.35+0.65*band/16),width,height*0.65/16+0.5)
            snapshot.push_clip(rect)
            snapshot.push_opacity(fraction*0.85)
            snapshot.push_blur(fraction*8)
            Gtk.Picture.do_snapshot(self,snapshot)
            snapshot.pop();snapshot.pop();snapshot.pop()

    # The Game Details hero must crop as the window changes width,
    # not grow vertically with the artwork's aspect ratio.
    hero_height=280

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.CONSTANT_SIZE

    def do_measure(self,orientation,for_size):
        if orientation==Gtk.Orientation.HORIZONTAL:
            return (0,0,-1,-1)

        height=max(
            1,
            int(self.hero_height),
        )

        return (
            height,
            height,
            -1,
            -1,
        )


CSS=b'''
@define-color accent_bg_color #76b900;
@define-color accent_color #95cf38;
@define-color accent_fg_color #102000;
/* libadwaita 1.6+ applies the desktop accent through these variables;
   rtxForge keeps its own green, as the Windows app does. */
:root { --accent-bg-color: #76b900; --accent-color: #95cf38; --accent-fg-color: #102000; }
.library-page-title { font-size: 20px; font-weight: 600; }
.forge-page-title { font-size: 28px; font-weight: 600; }
/* Game Details tabs (Windows GamePage pivot) */
.detail-tab-bar { background: transparent; margin: 8px 24px 0 4px; }
.detail-tabs toggle { padding: 4px 12px 6px; min-height: 0; border-radius: 6px; font-weight: 400; font-size: 14px; }
button.library-command { padding: 4px 10px; font-weight: 400; }
button.library-command label { font-weight: 400; }
.dim-label { opacity: 0.78; }
.operation-complete { color: #76b900; }

/*
 * Use libadwaita's native Nautilus-style surface hierarchy.
 *
 * view:
 *   light #ffffff
 *   dark  #1e1e1e
 *
 * sidebar:
 *   light #ececec
 *   dark  #2f2f2f
 *
 * Panels use the native foreground color translucently so they retain
 * clear separation in both appearances without introducing another
 * custom gray family.
 */
@define-color forge_top_bg @view_bg_color;
@define-color forge_lower_bg @window_bg_color;
/* Windows shell (Mica: title bar + navigation) and content layer. Every page
   and the hero fade use the layer color, so gradients stay seamless. */
@define-color forge_shell_bg mix(@window_bg_color,black,0.12);
@define-color forge_layer_bg mix(@window_bg_color,@window_fg_color,0.025);
@define-color forge_panel_bg alpha(@window_fg_color,0.12);
@define-color forge_library_card_a mix(@forge_lower_bg,@window_fg_color,0.08);
@define-color forge_library_card_b mix(@forge_lower_bg,@window_fg_color,0.13);
@define-color forge_library_card_hover mix(@forge_lower_bg,black,0.18);
@define-color forge_library_list_hover mix(@forge_lower_bg,@window_fg_color,0.18);


.forge-window-surface,
.forge-top-surface {
    background: @forge_top_bg;
}

.forge-library-surface {
    background: @forge_lower_bg;
}
scrolledwindow undershoot, scrolledwindow overshoot { background: none; border: none; box-shadow: none; }


.library-sticky-header.stuck {
    border-width: 0;
    border-style: none;
    box-shadow: none;
}


.library-sticky-header .view-action {
    min-width: 28px;
    padding: 4px 7px;
}


.library-sticky-header .library-filter-group button {
    padding: 4px 16px;
}

spinbutton.tuning-number-input text {
    padding-left: 10px;
    padding-right: 4px;
}


.library-sticky-header scale {
    padding: 0 2px;
}

/*
 * Compact dashboard state.
 *
 * This lives inside the native titlebar that already exists, so the
 * sticky state gains useful dashboard controls without adding another
 * vertical row.
 */

.sticky-dashboard-brand {
    margin-right: 2px;
}

.sticky-dashboard-app-icon {
    margin-right: 1px;
}

.sticky-dashboard-title {
    font-family: "Bakbak One";
    font-size: 14px;
    font-weight: 700;
    letter-spacing: -0.2px;
}

.sticky-mode-selector {
    padding: 2px;
    border-radius: 9px;
    background: alpha(@window_fg_color,0.07);
}

.sticky-mode-selector toggle {
    min-height: 24px;
    padding: 6px 14px;
    border-radius: 7px;
    background: transparent;
    border-color: transparent;
}

.sticky-mode-selector toggle:hover {
    background: alpha(@window_fg_color,0.06);
}

.sticky-mode-selector toggle:checked {
    background: alpha(@window_fg_color,0.12);
}

.sticky-mode-selector toggle label {
    font-size: 11px;
    font-weight: 600;
}

.sticky-dashboard-actions {
    margin-left: 1px;
}

.sticky-dashboard-actions button {
    min-height: 28px;
    padding: 4px 8px;
}

.sticky-dashboard-actions button label {
    font-size: 11px;
    font-weight: 600;
}

.sticky-dashboard-actions .forge-primary {
    padding: 4px 9px;
}

.settings-sidebar-surface {
    background: @sidebar_bg_color;
    min-width: 236px;
}

.settings-sidebar-header {
    padding: 24px 20px 12px;
}

.settings-navigation {
    background: transparent;
    padding: 8px 12px 20px;
}

.settings-navigation row {
    padding: 0;
    margin: 2px 0;
    border-radius: 10px;
}

.settings-navigation row box {
    padding: 11px 12px;
}

.settings-navigation row:selected {
    background: alpha(@window_fg_color,0.07);
    background-image: none;
    box-shadow: none;
}

.settings-navigation row:selected label {
    font-weight: 700;
}

.settings-main-surface {
    background: @window_bg_color;
}

.settings-content {
    padding: 24px 24px 28px;
}
.settings-content row { min-height: 56px; }
.settings-content popover row, dropdown popover row { min-height: 32px; padding: 4px 10px; margin: 0; }
.settings-content popover row > box, dropdown popover row > box { min-height: 0; padding: 0; margin: 0; }
.settings-navigation row image, .game-detail-nav row image { color: @window_fg_color; }
.settings-navigation row:selected image { color: @accent_color; }
/* Main window: Windows NavigationView selection (left accent pill, regular weight). */
.forge-main-sidebar .settings-navigation row { border-radius: 6px; }
.forge-main-sidebar .settings-navigation row box { padding: 9px 12px; }
.forge-main-sidebar .settings-navigation row:selected {
    background-color: alpha(@window_fg_color,0.06);
    background-image: linear-gradient(@accent_bg_color, @accent_bg_color);
    background-size: 3px 16px;
    background-position: left center;
    background-repeat: no-repeat;
}
.forge-main-sidebar .settings-navigation row:selected label { font-weight: 400; }
.forge-main-sidebar .settings-navigation row:selected image { color: @window_fg_color; }
.forge-nav-footer { padding-top: 0; padding-bottom: 12px; }
/* Windows compact navigation rail (641-1007 px): icons only. */
.nav-compact .forge-main-sidebar .settings-sidebar-header { padding-left: 12px; padding-right: 12px; }
.nav-compact .forge-main-sidebar .settings-navigation { padding-left: 6px; padding-right: 6px; }

.settings-footer {
    padding: 14px 18px;
    background: @window_bg_color;
    border-top: none;
}


button.game-detail-close {
    min-width: 36px;
    min-height: 36px;
    padding: 0;
    border-radius: 999px;
    background: alpha(#161616,0.82);
    color: white;
}

button.game-detail-close.light {
    background: alpha(white,0.82);
    color: #161616;
}

button.game-detail-close:hover {
    background: alpha(#161616,0.88);
}

button.game-detail-close.light:hover {
    background: alpha(white,0.90);
}

.game-banner { background: @window_bg_color; }

.game-detail-root {
    background: @window_bg_color;
}

.game-detail-sidebar {
    min-width: 210px;
    background: @sidebar_bg_color;
    padding: 18px 10px 14px;
}

.game-detail-sidebar-header {
    padding: 4px 10px 14px;
}

.game-detail-nav {
    background: transparent;
}

.game-detail-nav row {
    margin: 2px 0;
    padding: 0;
    border-radius: 10px;
    border-left: 3px solid transparent;
}

.game-detail-nav row box {
    padding: 10px 11px 10px 9px;
}

.game-detail-nav row:selected {
    background: alpha(@window_fg_color,0.055);
    background-image: none;
    border: none;
    box-shadow: none;
}

.game-detail-nav row:selected label {
    font-weight: 700;
}

.game-detail-main {
    background: @window_bg_color;
}

.game-detail-meta {
    color: alpha(@window_fg_color,0.84);
    font-size: 13px;
    text-shadow: none;
}

/* Compact artwork credit cards. */
.art-credit-pods {
    margin-top: 4px;
}

.art-credit-pod {
    padding: 16px;
    border-radius: 12px;
    background: alpha(@window_fg_color,0.075);
}

.art-credit-pod .heading {
    font-size: 13px;
}

.art-credit-pod .dim-label {
    font-size: 11px;
}

.art-credit-pod button {
    margin-top: 4px;
}

.game-detail-summary {
    color: alpha(@window_fg_color,0.84);
    font-size: 12px;
    text-shadow: none;
}

.detail-footer {
    padding: 11px 16px;
    background: @window_bg_color;
    border-top: 1px solid alpha(@window_fg_color,0.10);
}

.detail-footer-actions {
    min-height: 32px;
}

.banner-shade {
    background: linear-gradient(
        to bottom,
        alpha(@window_bg_color,0.08) 0%,
        alpha(@window_bg_color,0.30) 28%,
        alpha(@window_bg_color,0.72) 52%,
        alpha(@window_bg_color,0.94) 76%,
        @window_bg_color 100%
    );
}

/*
 * Hero typography separation.
 * Apply the treatment to title, metadata, summary and status badge text.
 */
/* Compact, stable Library card labels. */
.game-card .card-info {
    padding: 0;
}
.game-card .card-footer {
    padding: 8px;
    background: alpha(black,0.09);
    border-radius: 0 0 12px 12px;
}
.game-card .card-footer .library-meta-row { margin-top: 0; }


.game-card .card-title {
    font-size: 16px;
    font-weight: 700;
    min-height: 0;
    margin: 12px 16px;
}

.game-card .card-meta {
    font-size: 9px;
    min-height: 0;
    margin: 0;
    opacity: 0.7;
}

.game-card .game-details {
    font-size: 11px;
    min-height: 28px;
    padding: 3px 8px;

    background: alpha(@window_fg_color,0.12);
    color: @window_fg_color;
    border-color: alpha(@window_fg_color,0.08);
    box-shadow: none;
}

.game-card .game-details label {
    color: inherit;
}

.game-card .game-details:hover {
    background: alpha(@window_fg_color,0.16);
    color: @window_fg_color;
    border-color: transparent;
}

.game-card .game-details:hover label {
    color: @window_fg_color;
}


.game-card .card-title.art-title-xs {
    font-size: 16px;
}

.game-card .card-title.art-title-sm {
    font-size: 16px;
}

.game-card .card-title.art-title-md {
    font-size: 16px;
}

.game-card .card-title.art-title-lg {
    font-size: 16px;
}

.game-card.art-card-xs .game-details {
    font-size: 9px;
    min-height: 22px;
    padding: 1px 5px;
}

.game-card.art-card-sm .game-details {
    font-size: 10px;
    min-height: 24px;
    padding: 2px 6px;
}

.game-card.art-card-md .game-details {
    font-size: 10px;
    min-height: 26px;
    padding: 2px 7px;
}

.game-card.art-card-lg .game-details {
    font-size: 11px;
    min-height: 28px;
    padding: 3px 8px;
}

/* Gtk.ColumnView utility classes still used by the current List view. */

.library-list-location {
    font-size: 10px;
    opacity: 0.72;
}

.library-list-status-text {
    font-size: 11px;
    font-weight: 600;
}

.library-list-status-dot {
    font-size: 11px;
}

.library-list-status-dot.installed {
    color: #76b900;
}

.library-list-status-dot.available {
    color: #f6c344;
}

.library-list-status-dot.unavailable {
    color: @error_color;
}

.library-list-chip {
    padding: 3px 6px;
    border-radius: 7px;

    background: alpha(@window_fg_color,0.08);
    border: 1px solid alpha(@window_fg_color,0.07);

    font-size: 10px;
    font-weight: 500;
}

.library-list-chip.active {
    color: #8fd400;
    background: alpha(#76b900,0.14);
    border-color: alpha(#76b900,0.28);
}


/* ==========================================================
 * STRUCTURED GTK COLUMN VIEW
 * RTXFORGE_COLUMNVIEW_SURGICAL_FIX_V2
 * ========================================================== */

columnview.library-column-view {
    background: transparent;
}


/* Thin, readable, interactive controller. */


columnview.library-column-view header button label {
    margin: 0;
    padding: 0;

    color: @window_fg_color;

    font-size: 13px;
    font-weight: 700;
    opacity: 1;
}

columnview.library-column-view header button image {
    opacity: 0.82;
}

columnview.library-column-view header button:hover {
    background: alpha(@window_fg_color,0.085);
}

columnview.library-column-view header button:active {
    background: alpha(@window_fg_color,0.13);
}


/* Equal physical padding at both List edges. */
columnview.library-column-view listview {
    background: transparent;
    padding: 16px 0 0;
}


columnview.library-column-view listview row:nth-child(even) {
    background: @forge_library_card_b;
}

columnview.library-column-view listview row:hover,
columnview.library-column-view listview row:nth-child(even):hover {
    background: @forge_library_list_hover;
}


/* Same horizontal inset as the controller. */
.library-column-cell {
    min-height: 0;
    padding: 0;
}

.library-column-game {
    padding-left: 8px;
    padding-right: 8px;
}

.library-column-actions {
    padding-left: 0;
    padding-right: 0;
}


/* 96x45 wide artwork with clipping at every layer. */



.library-meta-row {
    min-height: 24px;
}

.game-card .library-meta-row {
    margin-top: 6px;
}

.library-meta-pill {
    min-width: 0;
    min-height: 0;

    padding: 0;
    margin: 0;

    border: none;
    border-width: 0;
    border-color: transparent;
    border-radius: 999px;
    box-shadow: none;

    font-size: 9px;
    font-weight: 700;
    letter-spacing: 0.42px;
}

.library-pill-icon {
    min-width: 11px;
    min-height: 11px;

    color: #bfbfbf;
    opacity: 1;
}

.library-pill-text {
    font-size: 9px;
    font-weight: 700;
    letter-spacing: 0.42px;
}


.library-test-pill.test-tested .library-pill-icon {
    color: #76b900;
}

/* STEAM / NON-STEAM */
.library-source-pill {
    background: alpha(#c5c5c5,0.55);
    border: none;
    border-color: transparent;
    box-shadow: none;
    color: #242424;
}


/* UNTESTED */


/* Tested/result */
.library-test-pill.test-tested {
    background: @view_bg_color;
    border: none;
    border-color: transparent;
    box-shadow: none;
    color: #dadada;
}

.library-test-pill.pill-working {
    background: mix(@view_bg_color,#76b900,0.18);
    color: #a8db4e;
}

.library-test-pill.pill-issue {
    background: mix(@view_bg_color,@error_color,0.20);
    color: #ffaaa5;
}

.library-test-pill.pill-bench {
    background: mix(@view_bg_color,@window_fg_color,0.10);
    color: #d2d2d2;
}


/* Before first bind, visually match UNTESTED. */
.library-test-pill:not(.test-untested):not(.test-tested) {
    background: #d3d3d3;
    border: none;
    border-color: transparent;
    box-shadow: none;
    color: #4c4c4c;
}


/* Pill glyphs belong to the state, not to a generic icon palette. */
.library-source-pill .library-pill-icon {
    color: #242424;
}


.library-test-pill.test-tested.pill-bench .library-pill-icon {
    color: #d2d2d2;
}


.library-test-pill.test-untested {
    background: mix(@view_bg_color,#f5a623,0.28);
    border: none;
    border-color: transparent;
    box-shadow: none;
    color: #ffb74f;
}

.library-test-pill.test-untested .library-pill-icon {
    color: #ffb74f;
}

.library-test-pill.pill-na {
    background: mix(@view_bg_color,@window_fg_color,0.10);
    border: none;
    border-color: transparent;
    box-shadow: none;
    color: #c9c9c9;
}

.library-test-pill.pill-na .library-pill-icon {
    color: #c9c9c9;
}

.library-test-pill.test-tested.pill-working .library-pill-icon {
    color: #a8db4e;
}

.library-test-pill.test-tested.pill-issue .library-pill-icon {
    color: #ffaaa5;
}


/* Dot/status and test pill use the same protected width. */
.library-status-stack {
    min-width: 108px;
}

.library-status-line {
    min-width: 108px;
    min-height: 20px;
}

.library-status-primary {
    background: transparent;
    border: none;
    border-radius: 999px;
    box-shadow: none;
}


/* Neutral actions. */
.library-column-actions button {
    min-width: 0;
    min-height: 30px;
    padding: 4px 8px;

    background: alpha(@window_fg_color,0.12);
    color: @window_fg_color;

    border-color: alpha(@window_fg_color,0.08);
    box-shadow: none;
}

.library-column-actions button label,
.library-column-actions button image {
    color: inherit;
}


.library-column-actions button:hover {
    background: alpha(@window_fg_color,0.16);
    color: @window_fg_color;
    border-color: transparent;
}

.library-column-actions button:hover label,
.library-column-actions button:hover image {
    color: @window_fg_color;
}


.game-card .poster-fallback {
    font-size: 14px;
    padding: 10px;
}


.game-banner-title {
    color: @window_fg_color;
    font-family: "Bakbak One";
    /* Windows GamePage: LineHeight = 1.1 x font size. */
    line-height: 1.1;
    font-size: 42px;
    font-weight: 400;
    letter-spacing: -0.8px;
    text-shadow: 0 0 8px alpha(black,0.39), 0 0 20px alpha(black,0.21);
}

.game-banner-title.detail-title-md {
    font-size: 36px;
    letter-spacing: -0.6px;
}

.game-banner-title.detail-title-sm {
    font-size: 32px;
    letter-spacing: -0.4px;
}

.game-banner-title.detail-title-xs {
    font-size: 28px;
    letter-spacing: -0.2px;
}

.progress-content {
    /* More breathing room against the modal's outer edges. */
    padding: 24px;
    color: @window_fg_color;
}

.progress-shade {
    background: @window_bg_color;
}

.done-shade {
    background: alpha(#050505,0.60);
}

.done-fallback {
    background: @window_bg_color;
}

.art-progress {
    color: white;
}

/*
 * White translucent hairlines.
 * Previous patch used 2px; these are 70% thinner.
 */
.progress-panel {
    border-radius: 0;
    border: none;
    background: @window_bg_color;
}

.progress-panel.done {
    background: @window_bg_color;
}
.progress-panel.done .progress-content { padding: 20px 24px; }

.progress-poster-frame {
    border-radius: 14px;

    /*
     * Neutral fallback only.
     * artwork_accent() overrides the border color per game.
     *
     * Keep the frame itself outside the clipping surface so the
     * rounded accent edge stays clean instead of being cut off.
     */
    box-shadow: none;
    outline: none;
    border: 3px solid alpha(white,0.18);
    background: transparent;
    padding: 0;
}

.progress-poster {
    border-radius: 11px;
    background: transparent;
}

.job-title {
    font-size: 28px;
    font-weight: 600;
}

/* Operation dialog: one step layout for checking and progress. */
.operation-step .progress-poster-frame {
    border-width: 2px;
    border-radius: 12px;
}
.operation-step .job-title {
    font-size: 20px;
}
.operation-steps {
    font-size: 0.82em;
    padding: 5px 16px;
    border-radius: 17px;
    background: alpha(@window_fg_color, 0.09);
}
.operation-step-number {
    min-width: 20px;
    min-height: 20px;
    background: alpha(@window_fg_color, 0.10);
    border-radius: 999px;
}
.operation-current .operation-step-number {
    background: @accent_bg_color;
    color: @accent_fg_color;
    font-weight: 600;
}
.operation-done .icon { color: @accent_color; }
.operation-flow button.operation-done-button { min-width: 0; padding: 6px 18px; background: @accent_bg_color; color: @accent_fg_color; }
.operation-flow button.operation-done-button:hover { background: mix(@accent_bg_color,@accent_fg_color,0.08); }
.operation-failed .icon { color: @warning_color; }

.result-success {
    color: white;
}

.result-success-circle {
    min-width: 56px;
    min-height: 56px;
    border-radius: 999px;
    background: #2fbf61;
    color: white;
    padding: 0;
}

.result-error {
    background: #b93340;
    color: white;
    border-radius: 99px;
    padding: 14px;
}

.done-title {
    color: #2fbf61;
    font-size: 28px;
    font-weight: 600;
}

button.done-button,
button.done-button.suggested-action {
    background: #2fbf61;
    color: #073b1b;

    border-radius: 11px;

    min-height: 36px;
    padding: 8px 20px;
}

button.done-button label,
button.done-button.suggested-action label {
    color: #073b1b;
    font-weight: 600;
}

button.done-button:hover,
button.done-button.suggested-action:hover {
    background: #35c96a;
}

.progress-footer {
    min-height: 0;
}

.progress-footer button {
    min-height: 34px;
    padding: 7px 14px;
}

.progress-inline-cancel {
    min-height: 30px;
    padding: 5px 14px;

    background: alpha(@window_fg_color,0.08);
    color: @window_fg_color;

    border: 1px solid alpha(white,0.10);
}

.progress-inline-cancel:hover {
    background: alpha(@window_fg_color,0.12);
}

.art-progress progressbar trough {
    min-height: 9px;
    border-radius: 99px;
}

.art-progress progressbar progress {
    min-height: 9px;
    border-radius: 99px;
}

.progress-content label {
    color: @window_fg_color;
}


.control-pod {
    padding: 16px 24px;
    border-radius: 12px;
    background: @forge_panel_bg;
    border: 1px solid transparent;
}
.control-pod scale { padding: 5px 2px; }

.view-action { padding: 5px 8px; margin: 0; min-width: 20px; }
.mode-selector {
    padding: 4px;
    border-radius: 12px;
    background: mix(@view_bg_color,@forge_panel_bg,0.72);
}

.mode-selector toggle {
    padding: 8px 18px;
    min-height: 24px;
    border-radius: 9px;
    background: transparent;
    border-color: transparent;
}

.mode-selector toggle:hover {
    background: alpha(@window_fg_color,0.06);
}

.mode-selector toggle:checked {
    background: alpha(@window_fg_color,0.12);
}
.dashboard-icon { margin: 0 6px 0 0; }
.dashboard-actions { margin: 0; }

.dashboard-actions button label { font-weight: 600; }
button.dlss-outline {
    background: alpha(@window_fg_color,0.14);
    background-image: none;
    border: 1px solid alpha(@window_fg_color,0.22);
    box-shadow: none;
    color: @window_fg_color;
}
button.dlss-outline:hover { background: alpha(@window_fg_color,0.20); }
button.dlss-outline:active { background: alpha(@window_fg_color,0.25); }
.dashboard-tuning .control-pod scale { padding: 2px; }

/* rtxForge dashboard tuning typography */
.dashboard-tuning .control-pod {
    padding: 16px 24px;
}

.dashboard-tuning .heading {
    font-size: 13px;
}

.dashboard-tuning .dim-label {
    font-size: 11px;
}

.dashboard-tuning spinbutton,
.dashboard-tuning dropdown {
    font-size: 12px;
}
.mode-bar {
    padding: 16px;

    /* Halfway between the base view and the normal tuning panels. */
    background: mix(@view_bg_color,@forge_panel_bg,0.50);
}
.mode-bar .mode-description {
    font-size: 10px;
}
.mode-bar toggle label {
    font-size: 11px;
}
.operation-bubble {
    border-radius: 15px;
    padding: 9px 10px 9px 12px;
    background: @view_bg_color;
    border: 1px solid alpha(@window_fg_color,0.10);
    box-shadow: 0 5px 18px alpha(black,0.32);
}
.operation-bubble .operation-complete { color: #2fbf61; }
.operation-bubble .operation-error { color: #ff7b72; }
.operation-dismiss {
    min-width: 28px;
    min-height: 28px;
    padding: 0;
    border-radius: 999px;
}
.title-action { min-width: 26px; min-height: 26px; padding: 8px 12px; margin: 3px; }

.hero-title { font-family: "Bakbak One"; font-size: 30px; font-weight: 400; letter-spacing: -0.6px; }
.eyebrow { color: #76b900; font-weight: 800; font-size: 9px; letter-spacing: 1.7px; }
.hero {
    background: transparent;
    border: 0;
    border-radius: 0;
    padding: 0;
}
.forge-primary {
    background: #76b900;
    color: #173000;
    font-weight: 600;
    padding: 10px 18px;
}

.forge-primary label {
    color: #173000;
}

.forge-primary:hover {
    background: #8fd000;
    color: #102600;
}

.forge-primary:hover label {
    color: #102600;
}

/* Disabled primary actions read as disabled, not as green with dark text. */
.forge-primary:disabled,
.forge-primary:disabled:hover {
    background: alpha(@window_fg_color,0.08);
    color: alpha(@window_fg_color,0.45);
}

.forge-primary:disabled label,
.forge-primary:disabled image {
    color: alpha(@window_fg_color,0.45);
}
.bulk-remove { color: #ff928c; padding: 10px 16px; }
.pill { border-radius: 99px; padding: 5px 10px; background: alpha(@window_fg_color,0.07); font-size: 11px; }
.game-card {
    border-radius: 14px;
    background: @forge_library_card_a;
    border: 2px solid transparent;
}

.game-card.library-stripe-a {
    background: @forge_library_card_a;
}

.game-card.library-stripe-b {
    background: @forge_library_card_b;
}


.game-card.selected { border-color: transparent; box-shadow: none; }

.library-ghost-card {
    border-radius: 14px;
    background: alpha(@window_fg_color,0.06);
    border: 2px solid transparent;
}

.library-ghost-icon {
    color: alpha(@window_fg_color,0.66);
}

.poster-button { padding: 0; border: 0; border-radius: 11px 11px 0 0; }
.poster { border-radius: 11px 11px 0 0; background: #252525; }

/* Poster / Wide Capsule artwork is an inset rounded surface.
 * Transparent corners expose the card's own label-area background,
 * including the artwork accent while selected.
 */
.game-card .poster-button {
    outline: none;
    background-image: none;
    padding: 0;
    border: 0;
    border-width: 0;
    border-radius: 14px;
    background: transparent;
    box-shadow: none;
}

.game-card .poster {
    border-radius: 14px;
    background: transparent;
}


/* Poster / Wide Capsule artwork inset.
 * The frame itself owns both the 3.5px stroke and the corner-fill
 * color, so antialiased rounded corners cannot expose dark gaps.
 */


/* 14px outer radius - 3.5px inset = 10.5px inner artwork radius. */


.poster-fallback { color: #a6a6a6; padding: 22px; font-weight: 800; font-size: 19px; }
.card-info { padding: 10px 12px 12px; }
.card-title {
    color: @window_fg_color;
    font-weight: 500;
    font-size: 18px;
    letter-spacing: 0;
}
.card-meta { font-size: 10px; opacity: 0.7; }

.library-pill.state-detected, .state-detected { color: @warning_color; }
.subset-offer { background: alpha(currentColor,0.05); border-radius: 12px; padding: 12px 14px; }
.subset-badge { border-radius: 999px; padding: 2px 8px; }
.subset-badge.available { background: alpha(@success_color,0.18); color: @success_color; }
.subset-badge.unavailable { background: alpha(currentColor,0.08); color: alpha(currentColor,0.6); }
.overview-fact-icon { margin-right: 6px; }
/* Extras rows: Windows settings-card padding and the 98x46 capsule in a 2px accent bezel. */
.extras-list > row.extras-row { min-height: 68px; }
.extras-list.boxed-list-separate > row { margin-bottom: 4px; }
.extras-list.boxed-list-separate > row:last-child { margin-bottom: 0; }
.extras-art { border: 2px solid alpha(@window_fg_color,0.15); border-radius: 8px; min-width: 94px; min-height: 42px; margin-right: 12px; }
.extras-list { margin-top: 8px; }
button.hero-restore image { color: #ff928c; }
.overview-facts flowboxchild { padding: 0; }
.overview-banner { border-radius: 8px; }
.overview-fact-value { font-weight: 600; }
.poster-os-badge { min-width: 12px; min-height: 22px; padding: 0 5px; background: alpha(black,0.35); border: 1px solid alpha(white,0.22); border-radius: 6px; }
.poster-os-badge image { color: white; }
.cover-badge { background: alpha(black,0.65); color: white; text-shadow: 0 1px 3px black; padding: 5px 8px; border-radius: 8px; font-size: 10px; font-weight: 700; }
.cover-badge.unavailable { color: #ffb3ad; }



.selection-controls {
    padding: 0 17px 15px;
}


.selection-action {
    min-width: 34px;
    min-height: 34px;
    padding: 5px;
    border-radius: 8px;
}

.selection-action image {
    min-width: 16px;
    min-height: 16px;
}

.forge-toasts toast {
    background: @view_bg_color;
    background-image: none;
    color: @window_fg_color;
}

.panel-body { padding: 24px; }
.panel-body.review-check-body { padding: 16px 24px; }
.modal-panel .panel-shell, .modal-panel headerbar { background: @window_bg_color; background-image: none; }
floating-sheet > sheet { box-shadow: 0 16px 52px 8px alpha(black,0.38), 0 5px 18px alpha(black,0.24); }
.review-summary { padding: 0 0 8px; }
button, button label, toggle-group toggle { font-weight: 500; }
button.suggested-action,
button.suggested-action label {
    color: @accent_fg_color;
    font-weight: 500;
}


/* A little more air in the application titlebar. */


/* ----------------------------------------------------------
 * Library toolbar: dense, but not cramped.
 * Internal spacing stays inside the 8/12px system.
 * ---------------------------------------------------------- */


/* Library toolbar controls: 38 px, between GNOME's 34 px and the old 44 px. */
.library-sticky-header entry {
    min-height: 38px;
}

.library-sticky-header button, .library-sticky-header toggle {
    min-height: 28px;
    padding: 5px 10px;
}


/* Column header gets matching vertical room. */
columnview.library-column-view header {
    border-radius: 12px;
    background: alpha(@window_fg_color,0.025);
    border-bottom: 1px solid alpha(@window_fg_color,0.11);
    box-shadow: none;
    min-height: 34px;
}

columnview.library-column-view header button {
    margin: 0;
    padding: 1px 8px 1px 18px;
    border-width: 0;
    border-radius: 4px;
    background: transparent;
    box-shadow: none;
    color: @window_fg_color;
    font-size: 13px;
    font-weight: 700;
    opacity: 1;
    min-height: 32px;
    padding-top: 3px;
    padding-bottom: 3px;
}


/* ----------------------------------------------------------
 * List rows
 * ---------------------------------------------------------- */

/* Exact 10% reduction from the previous 12px title. */


/* 4px margin above + below adjacent rows = 8px row gap. */


/* ----------------------------------------------------------
 * Missing List artwork
 *
 * Same 96x45 surface as EVERY normal artwork widget.
 * No 100x49 ghost child. The 100x49 outer frame remains shared.
 * ---------------------------------------------------------- */


/* ----------------------------------------------------------
 * Bottom floating controls
 * ---------------------------------------------------------- */

.selection-count-pill {
    border-radius: 999px;
    background: alpha(@view_bg_color,0.92);
    border: 1px solid alpha(@window_fg_color,0.10);
    box-shadow: 0 1px 3px alpha(black,0.20);
    min-width: 0;
    min-height: 26px;
    padding: 4px 12px;
}

.selection-count {
    font-size: 11px;
    font-weight: 600;
    margin: 0;
    padding: 0;
}


/* ----------------------------------------------------------
 * FlowBox wrapper itself must NEVER paint a hover rectangle.
 * Only the artwork accent ring is the gallery hover affordance.
 * ---------------------------------------------------------- */


/* Do not brighten the whole Poster/Wide card on hover. */
.game-card.library-stripe-a:hover {
    background: @forge_library_card_a;
}

.game-card.library-stripe-b:hover {
    background: @forge_library_card_b;
}


/* ----------------------------------------------------------
 * Poster / Wide artwork frame
 *
 * The picture is clipped inside the 3px frame band, with an 11px inner radius.
 * The opaque border cannot blend with image pixels beneath it.
 * ---------------------------------------------------------- */

.game-card .gallery-artwork-ring {
    border-radius: 14px;
    /* No stroke at rest; the game color shows on hover and the lighter band when selected. */
    border: 3px solid transparent;
    box-shadow: none;
    background: transparent;
}

.game-card .gallery-artwork-frame {
    border: none;
    border-radius: 14px;
    background: alpha(@window_fg_color,0.16);
    box-shadow: none;
}

.game-card.library-stripe-a .gallery-artwork-frame {
    border-color: @forge_library_card_a;
    background: transparent;
    box-shadow: none;
}

.game-card.library-stripe-b .gallery-artwork-frame {
    border-color: @forge_library_card_b;
    background: transparent;
    box-shadow: none;
}

/* Image/button use the SAME outer radius.
 * The inset stroke paints above them rather than shrinking them.
 */
.game-card .gallery-artwork-frame .poster-button, .game-card .gallery-artwork-frame .poster {
    border-radius: 14px;
    background: transparent;
    margin: 0;
}


/* ----------------------------------------------------------
 * Windows card (ForgeGameCardGridStyle): 2px ring, art full width with
 * rounded inset artwork, title + status on the card surface.
 * ---------------------------------------------------------- */
.game-card { border-radius: 12px; }
.game-card .gallery-artwork-ring { border: 1px solid transparent; }
.game-card .poster-button, .game-card .poster,
.game-card .gallery-artwork-frame, .game-card .gallery-artwork-frame .poster-button,
.game-card .gallery-artwork-frame .poster { border-radius: 14px; }
.game-card .gallery-artwork-frame { background: alpha(@window_fg_color,0.06); }
.game-card .card-footer { background: transparent; padding: 0 12px 12px; border-radius: 0 0 10px 10px; }
.game-card .card-title, .game-card .card-title.art-title-xs, .game-card .card-title.art-title-sm,
.game-card .card-title.art-title-md, .game-card .card-title.art-title-lg {
    font-size: 14px; font-weight: 600; margin: 10px 12px 6px;
}

/* ----------------------------------------------------------
 * Native titlebar: slightly less cramped.
 * ---------------------------------------------------------- */

headerbar, .titlebar {
    background: @forge_shell_bg;
    background-image: none;
    border-width: 0;
    border-style: none;
    border-color: transparent;
    box-shadow: none;
    padding-top: 6px;
    padding-bottom: 6px;
}

/* Main window sidebar: the Settings sidebar, with one native 1px edge. */
.forge-split > .sidebar-pane {
    background: @sidebar_bg_color;
}
.forge-split > .sidebar-pane .settings-sidebar-surface {
    min-width: 0;
    background: transparent;
}
.forge-brand-reveal {
    transition: opacity 280ms cubic-bezier(0.1, 0.9, 0.2, 1), transform 280ms cubic-bezier(0.1, 0.9, 0.2, 1);
}
.forge-brand-reveal.brand-hidden {
    opacity: 0;
    transform: translateX(-16px);
    transition: opacity 140ms ease-in, transform 140ms ease-in;
}
.forge-sidebar-brand {
    padding: 18px 12px 12px 22px;
}
.library-status-pill.state-installed .library-pill-icon { color: #76b900; }
.library-status-pill.state-unsupported .library-pill-icon { color: @warning_color; }
.library-pill-os { opacity: 0.8; margin-left: 2px; }
.game-card.selected .library-status-pill .library-pill-icon { color: inherit; }
.forge-brand-title {
    font-family: "Bakbak One";
    font-size: 22px;
    font-weight: 400;
    letter-spacing: -0.4px;
}


/* ----------------------------------------------------------
 * Full hero spacing.
 *
 * The hero already lives inside the same 18px horizontal page gutter.
 * Make its internal panel/action rhythm 12px and let button horizontal
 * padding match the control-pod horizontal padding.
 * ---------------------------------------------------------- */

.dashboard-actions button {
    min-height: 34px;
    padding: 7px 12px;
    padding-left: 14px;
    padding-right: 14px;
}

.dashboard-tuning {
    margin-top: 0;
}


/* ----------------------------------------------------------
 * Search / ColumnView breathing room.
 * ---------------------------------------------------------- */

.library-sticky-header {
    min-height: 38px;
}


/* ----------------------------------------------------------
 * ONE List artwork implementation.
 *
 * Outer allocation: 100x49.
 * Visible image:    96x45.
 *
 * These values are identical for EVERY row.
 * ---------------------------------------------------------- */

.list-artwork {
    min-width: 96px;
    min-height: 45px;

    padding: 0;
    margin: 0;

    background: transparent;

    border: 2px solid transparent;
    border-radius: 10px;

    box-shadow: none;
}

.list-artwork-button {
    min-width: 96px;
    min-height: 45px;

    padding: 0;
    margin: 0;

    background: transparent;

    border: none;
    border-radius: 8px;

    box-shadow: none;
}

.list-artwork-picture {
    min-width: 96px;
    min-height: 45px;

    padding: 0;
    margin: 0;

    border-radius: 8px;

    background: transparent;
}

.list-artwork-fallback {
    min-width: 96px;
    min-height: 45px;

    padding: 0;
    margin: 0;

    border-radius: 8px;

    background: alpha(@window_fg_color,0.10);
}


/* ----------------------------------------------------------
 * List text rhythm.
 * ---------------------------------------------------------- */

.library-column-title {
    color: @window_fg_color;
    margin-bottom: 4px;
    font-size: 16px;
    font-weight: 700;
}

/* Joined Adwaita rows: only the collection boundary is rounded. */
columnview.library-column-view listview row {
    min-height: 0; margin: 0; padding: 0;
    border: 0; border-bottom: 1px solid @forge_lower_bg;
    border-radius: 0; background: @forge_library_card_a;
}
columnview.library-column-view listview row.joined-first { border-top-left-radius: 12px; border-top-right-radius: 12px; }
columnview.library-column-view listview row.joined-last { border-bottom-left-radius: 12px; border-bottom-right-radius: 12px; border-bottom: 0; }
list.review-list { border-radius: 12px; background: @forge_library_card_a; }
list.review-list > row { box-shadow: none; background-image: none; margin: 0; border-radius: 0; border-bottom: 1px solid @forge_lower_bg; }
list.review-list > row:first-child { border-top-left-radius: 12px; border-top-right-radius: 12px; }
list.review-list > row:last-child { border-bottom-left-radius: 12px; border-bottom-right-radius: 12px; border-bottom: 0; }
.artwork-editor { padding: 16px; border: 0; border-radius: 12px; background: @card_bg_color; }
.artwork-preview { border: 2px solid alpha(@window_fg_color,0.15); border-radius: 8px; }
.review-bezel { border: 2px solid alpha(@window_fg_color,0.15); border-radius: 8px; margin: 10px 0; }
.unsupported-notice, .unsupported-notice > row { background: mix(@window_bg_color, @error_bg_color, 0.48); box-shadow: none; }
.unsupported-caution, .unsupported-badge { color: #e5b54a; }
.support-info { color: #e5b54a; min-width: 28px; min-height: 28px; padding: 0; border-radius: 50%; background: alpha(@window_bg_color,0.9); }
.review-badge { font-size: 11px; font-weight: 700; border-radius: 6px; padding: 4px 8px; background: alpha(@window_fg_color,0.08); }
.review-game .title { font-weight: 700; }



/* ----------------------------------------------------------
 * Action buttons.
 *
 * No unavailable-specific width/min-width/padding exists.
 * All three states share the same primary button.
 * ---------------------------------------------------------- */

/* Width requests on the shared buttons include their padding and border. */


/* ----------------------------------------------------------
 * Gallery FlowBox wrapper never paints its own hover card.
 * ---------------------------------------------------------- */

flowbox.library-flow flowboxchild, flowbox.library-flow flowboxchild:hover, flowbox.library-flow flowboxchild:active, flowbox.library-flow flowboxchild:selected, flowbox.library-flow flowboxchild:focus {
    padding: 0;
    border-width: 0;
    background: transparent;
    background-image: none;
    border-color: transparent;
    box-shadow: none;
    outline: none;
}



columnview.library-column-view header button:first-child { padding-left: 52px; }
.presets-header { padding: 2px 0; border-radius: 6px; }
.presets-hint-light {
    min-width: 5px;
    min-height: 5px;
    border-radius: 99px;
    background: #c9c9c9;
    animation: presets-blink 1.3s step-end 3;
}
@keyframes presets-blink {
    0%, 40% { opacity: 1; }
    50%, 100% { opacity: 0; }
}
/* ----------------------------------------------------------
 * Windows surfaces: shell (title bar + navigation) and one content layer.
 * ---------------------------------------------------------- */
.forge-split > .sidebar-pane, .forge-main-sidebar { background: @forge_shell_bg; }
.forge-window-surface, .forge-top-surface, .forge-library-surface,
.game-detail-root, .game-banner, .game-detail-main, .detail-tab-bar { background: @forge_layer_bg; }
.banner-shade {
    /* Side fade under the poster and title (as Game Mode's scrim), so an
     * accent-coloured title never sits on same-coloured artwork. */
    background-image:
        linear-gradient(to right, alpha(@forge_layer_bg,0.86) 0%, alpha(@forge_layer_bg,0.62) 42%, alpha(@forge_layer_bg,0) 74%),
        linear-gradient(to bottom,
        alpha(@forge_layer_bg,0.08) 0%, alpha(@forge_layer_bg,0.30) 28%,
        alpha(@forge_layer_bg,0.72) 52%, alpha(@forge_layer_bg,0.94) 76%, @forge_layer_bg 100%);
}
.game-card, .game-card.library-stripe-a, .game-card.library-stripe-b { background: mix(@forge_layer_bg,@window_fg_color,0.06); }

.game-detail-root .settings-footer { background: @forge_layer_bg; border-top: none; box-shadow: none; }
.banner-edge { background: @forge_layer_bg; min-height: 2px; }
.detail-footer { background: @forge_layer_bg; border-top: none; box-shadow: none; }
'''

def profile_icon(mode):
    return {'nr-only':'rtx-brush-symbolic','mfg-only':'rtx-windows-symbolic','nr-mfg':'rtx-sparkle-symbolic'}[mode]

def profile_label(mode,text):
    box=Gtk.Box(spacing=6)
    box.append(Gtk.Image.new_from_icon_name(profile_icon(mode)))
    caption=label(text);caption.set_wrap(False);caption.set_single_line_mode(True)
    box.append(caption)
    return box

def label(text,css=None):
    w=Gtk.Label(label=str(text),xalign=0,wrap=True)
    if css:w.add_css_class(css)
    return w
BUTTON_IMAGES=weakref.WeakSet()
BUTTON_GLYPHS=True

def set_button_glyphs(active):
    global BUTTON_GLYPHS
    BUTTON_GLYPHS=bool(active)
    for image in tuple(BUTTON_IMAGES):image.set_visible(BUTTON_GLYPHS)

def action_icon(text):
    text=text.lower()
    # Whole word: "Presets" contains "reset".
    if text.split()[:1]==['reset']:return 'document-revert-symbolic'
    for words,icon in (
        (('diagnos','check','verify'),'system-search-symbolic'),
        (('restore','undo','recovery'),'edit-undo-symbolic'),
        (('update dlss','update'),'network-transmit-receive-symbolic'),
        (('select all','select games','choose games'),'selection-mode-symbolic'),
        (('install','download'),'folder-download-symbolic'),
        (('apply',),'object-select-symbolic'),
        (('save',),'document-save-symbolic'),
        (('refresh','retry'),'view-refresh-symbolic'),
        (('details',),'help-about-symbolic'),
        (('folder','browse','open'),'folder-open-symbolic'),
        (('cancel','close'),'window-close-symbolic'),
        (('continue','next'),'go-next-symbolic'),
        (('done','select','confirm'),'object-select-symbolic'),
        (('clear','remove','delete'),'edit-clear-symbolic'),
        (('settings','preset','configure'),'emblem-system-symbolic'),
        (('play',),'media-playback-start-symbolic'),
        (('tools',),'preferences-system-symbolic'),
        (('report','activity','log','copy'),'text-x-generic-symbolic'),
        (('back','previous'),'go-previous-symbolic'),
        (('repair',),'applications-utilities-symbolic'),
        (('search','find'),'system-search-symbolic'),
        (('load more','show more'),'view-more-horizontal-symbolic'),
        (('use for','use with'),'object-select-symbolic'),
    ):
        if any(word in text for word in words):return icon
    # States such as "In use" or "Unavailable" are not actions: no glyph,
    # rather than a chevron that suggests navigation.
    return None

class ActionButton(Gtk.Button):
    """Keep the Button label API while displaying an optional action icon."""
    def __init__(self,text,icon):
        super().__init__(valign=Gtk.Align.CENTER)
        content=Gtk.Box(spacing=10,halign=Gtk.Align.CENTER,valign=Gtk.Align.CENTER)
        if icon:
            theme=Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
            image=Gtk.Image.new_from_icon_name(icon if theme.has_icon(icon) else 'go-next-symbolic')
            image.set_pixel_size(14)
            image.set_visible(BUTTON_GLYPHS);BUTTON_IMAGES.add(image)
            content.append(image)
        self.text_label=label(text);self.text_label.set_wrap(False)
        content.append(self.text_label);self.set_child(content)
        self.update_property([Gtk.AccessibleProperty.LABEL],[text])
        self.connect('map',self._share_row_width)
    def _share_row_width(self,*_):
        ancestor=self.get_parent()
        while ancestor and not isinstance(ancestor,Adw.ActionRow):ancestor=ancestor.get_parent()
        if ancestor is None:return
        group=ancestor.get_parent()
        if group is None:return
        size_group=getattr(group,'_action_widths',None)
        if size_group is None:
            size_group=Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
            group._action_widths=size_group
        size_group.add_widget(self)
    def get_label(self):return self.text_label.get_text()
    def set_label(self,text):
        self.text_label.set_text(text)
        self.update_property([Gtk.AccessibleProperty.LABEL],[text])

def button(text,fn,css=None):return icon_button(text,None if text.strip().lower()=='done' else action_icon(text),fn,css)
def icon_button(text,icon,fn,css=None):
    w=ActionButton(text,icon);w.connect('clicked',fn)
    if css:w.add_css_class(css)
    return w

def margins(w,n=16):
    for edge in ('start','end','top','bottom'):getattr(w,'set_margin_'+edge)(n)

def clear(box):
    while box.get_first_child():box.remove(box.get_first_child())
def row(title,subtitle=''):
    w=Adw.ActionRow(title=str(title),subtitle=str(subtitle));w.set_use_markup(False);return w

def demo_games():
    base=[
        ('Cyberpunk 2077','1091500'),
        ('Hogwarts Legacy','990080'),
        ('PRAGMATA','3357650'),
        ('Star Wars Outlaws','2842040'),
        ('Avatar: Frontiers of Pandora','2840770'),
        ('Forza Horizon 6',''),
    ]

    games=[]

    # Four complete copies = 24 cards. This is intentionally large
    # enough for visual smoke testing of the collapsing titlebar,
    # sticky Library controls, gradient and responsive card layout.
    for copy_index in range(4):
        for game_index,(name,appid) in enumerate(base):
            index=len(games)

            display_name=(
                name
                if copy_index==0
                else f'{name} · Demo {copy_index+1}'
            )

            games.append(
                {
                    'name':display_name,
                    'appid':appid,
                    'game':f'/preview/{name}/{copy_index}',
                    'exe':'Game.exe',
                    'source':'Steam' if appid else 'Non-Steam',
                    'library':'Games drive',
                    'blocked':'',
                    'installed':index<12,
                    'profile':(
                        'MFG Only'
                        if index<12
                        else 'Not installed'
                    ),
                }
            )

    return games


def library_state_smoke_games(games):
    """Build an exhaustive, write-disabled Library visual state matrix."""

    state_matrix=(
        {
            'suffix':'INSTALLED · REPAIR',
            'installed':True,
            'blocked':'',
            'profile':'NR + MFG',
            'feature_mode':'nr-mfg',
            'nr_strength':2.0,
            'sharpening_strength':0.5,
            'mfg_multiplier':4,
            'test_status':'Working',
        },
        {
            'suffix':'AVAILABLE · APPLY',
            'installed':False,
            'blocked':'',
            'profile':'Not installed',
            'feature_mode':'',
            'nr_strength':None,
            'sharpening_strength':None,
            'mfg_multiplier':None,
            'test_status':'Untested',
        },
        {
            'suffix':'NOT INSTALLED · BLOCKED',
            'installed':False,
            'blocked':(
                'State-smoke fixture: this game cannot currently '
                'receive features.'
            ),
            'profile':'Not installed',
            'feature_mode':'',
            'nr_strength':None,
            'sharpening_strength':None,
            'mfg_multiplier':None,
            'test_status':'Problem',
        },
        {
            'suffix':'NEEDS REPAIR · BLOCKED',
            'installed':True,
            'blocked':(
                'State-smoke fixture: managed files changed and '
                'require attention.'
            ),
            'profile':'MFG Only',
            'feature_mode':'mfg-only',
            'nr_strength':0.0,
            'sharpening_strength':0.1,
            'mfg_multiplier':4,
            'test_status':'Bench',
        },
    )

    # demo_games() already supplies four copies of every base title.
    # Group those copies together so each game's four states appear
    # directly beside/under one another rather than in four distant sets.
    grouped={}

    for game in games:
        base_name=str(
            game.get(
                'name',
                'Demo Game',
            )
        ).split(
            ' · Demo ',
            1,
        )[0]

        grouped.setdefault(
            base_name,
            [],
        ).append(game)

    result=[]

    for base_name,copies in grouped.items():
        for state_index,state in enumerate(state_matrix):
            template=(
                copies[state_index]
                if state_index < len(copies)
                else copies[0]
            )

            game=dict(template)

            game['name']=(
                base_name
                +' · '
                +state['suffix']
            )

            # Keep every row identity unique even if future demo data
            # supplies fewer than four physical copies.
            game['game']=(
                str(
                    template.get(
                        'game',
                        '/preview/'+base_name,
                    )
                )
                +f'/state-{state_index}'
            )

            game['installed']=state[
                'installed'
            ]

            game['blocked']=state[
                'blocked'
            ]

            game['profile']=state[
                'profile'
            ]

            game['feature_mode']=state[
                'feature_mode'
            ]

            game['nr_strength']=state[
                'nr_strength'
            ]

            game['sharpening_strength']=state[
                'sharpening_strength'
            ]

            game['mfg_multiplier']=state[
                'mfg_multiplier'
            ]

            game['test_record']={
                'status':state[
                    'test_status'
                ],
                'notes':'',
                'sessions':[],
            }

            result.append(
                game
            )

    # RTXFORGE_SMOKE_INSTALLED_STATUS_CYCLE
    # Exercise the three meaningful installed test states while keeping
    # Available / Not Installed fixtures available for N/A validation.
    installed_index=0

    for game in result:
        if (
            game.get('installed')
            and not game.get('blocked')
        ):
            game.setdefault(
                'test_record',
                {},
            )['status']=(
                'Working',
                'Untested',
                'Problem',
            )[
                installed_index % 3
            ]

            installed_index+=1

    return result


class PresentationDialog(Adw.Dialog):
    """Keep game-mode navigation and native zoom when a panel replaces its body."""
    def __init__(self,owner,**kwargs):
        self.owner=owner
        self._scaled_child=None
        self._raw_child=None
        factor=getattr(owner,'presentation_scale',1.0)
        for key in ('content_width','content_height'):
            if kwargs.get(key,0)>0:kwargs[key]=round(kwargs[key]*factor)
        super().__init__(**kwargs)

    def set_child(self,child):
        super().set_child(None)
        if self._scaled_child:self._scaled_child.release()
        self._raw_child=child
        if child is None:
            self._scaled_child=None
            return
        couch=getattr(self.owner,'couch',None)
        in_couch=couch and self.owner.input_stack.get_visible_child_name()=='couch'
        self.add_css_class('couch-dialog') if in_couch else self.remove_css_class('couch-dialog')
        game_controls=in_couch and couch.game and couch.page in ('game','features','tools','game_presets')
        self.add_css_class('couch-game-controls') if game_controls else self.remove_css_class('couch-game-controls')
        if not in_couch:
            super().set_child(child)
            self._scaled_child=None
            return
        host=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=8)
        nav=couch.panel_navigation(self)
        if nav and couch.navigation_position!='bottom':host.append(nav)
        host.append(child)
        if nav and couch.navigation_position=='bottom':host.append(nav)
        self._scaled_child=ScaledContent(host,getattr(self.owner,'presentation_scale',1.0))
        super().set_child(self._scaled_child)

    def get_child(self):
        return self._raw_child


class ResizablePanelWindow(Adw.Window):
    """Resizable transient panel with the small Adw.Dialog API we use."""

    def __init__(
        self,
        parent,
        title,
        width,
        height,
    ):
        super().__init__(
            application=parent.get_application(),
            transient_for=parent,
            modal=False,
            title=title,
            default_width=round(width*getattr(parent,'presentation_scale',1.0)),
            default_height=round(height*getattr(parent,'presentation_scale',1.0)),
            resizable=True,
        )

        keys=Gtk.EventControllerKey()
        keys.connect('key-pressed',lambda _,key,*args:(self.close(),True)[1] if key==Gdk.KEY_Escape and self._can_close else False)
        self.add_controller(keys)
        self._panel_parent=parent
        self._can_close=True
        self._requested_width=width
        self._requested_height=height

        # Keep a non-modal transient relationship for the window's lifetime.
        # Dropping it after map lets the compositor stack panels behind the app.
        self.set_destroy_with_parent(True)

        self.set_size_request(
            640,
            480,
        )

        self.connect(
            'close-request',
            self._on_close_request,
        )

    def _on_close_request(self,*_):
        if not self._can_close:
            return True

        if getattr(
            self._panel_parent,
            'dialog',
            None,
        ) is self:
            self._panel_parent.dialog=None

        return False

    # Compatibility with Adw.Dialog callers.
    def set_child(self,child):
        self.set_content(None)
        old=getattr(self,'_scaled_child',None)
        if old:old.release()
        self._raw_child=child
        self._scaled_child=None
        self.set_content(child)

    def get_child(self):
        return getattr(self,'_raw_child',None)

    def force_close(self):
        # This is intentionally stronger than Gtk.Window.close().
        # The custom panel X must always dismiss this transient window.
        self._can_close=True

        parent=getattr(
            self,
            '_panel_parent',
            None,
        )

        if (
            parent is not None
            and getattr(
                parent,
                'dialog',
                None,
            ) is self
        ):
            parent.dialog=None

        try:
            self.set_modal(False)
        except Exception:
            pass

        self.destroy()

    def set_can_close(self,value):
        self._can_close=bool(value)

    def get_can_close(self):
        return self._can_close

    def set_content_width(self,width):
        self._requested_width=int(width)
        self.set_default_size(
            self._requested_width,
            self._requested_height,
        )

    def set_content_height(self,height):
        self._requested_height=int(height)
        self.set_default_size(
            self._requested_width,
            self._requested_height,
        )

    def get_content_width(self):
        return max(
            1,
            self.get_width(),
        )

    def get_content_height(self):
        return max(
            1,
            self.get_height(),
        )



OPERATION_WORDS={
    'update': ('Review Updates / Repairs','Update / Repair Features','Updating'),
    # operation: (review title, action verb, progress verb)
    'install':('Review Installation','Install','Installing'),
    'repair':('Review Repair','Repair','Repairing'),
    'uninstall':('Review Restoration','Restore','Restoring'),
    'reset':('Review Presets','Apply Presets','Applying'),
    'update-dlss':('Review DLSS Update','Update','Updating'),
    'restore-dlss':('Review DLSS Restoration','Restore','Restoring'),
    'recovery':('Review Restoration','Restore','Restoring'),
    'cleanup':('Review Cleanup','Remove','Removing'),
    'tool':('Review Tool Installation','Install','Installing'),
    'nr-addons':('Review Split Render','Install Split Render','Installing Split Render'),
    'remove-nr-addons':('Review Split Render removal','Remove Split Render','Removing Split Render'),
    'tool-restore':('Review Tool Restoration','Restore','Restoring'),
    'artwork':('Review Artwork Sync','Sync','Syncing'),
    'steam-shortcut':('Review rtxForge in Steam','Apply','Applying'),
    'report':('Review Support Report','Export','Exporting'),
    'adopt':('Review Adoption','Adopt','Adopting'),
    'adopt-clean':('Review Adoption','Adopt and Reinstall','Reinstalling'),
    'global':('Review Library Change','Apply','Applying'),
    'menus':('Review Game Menus','Apply','Applying'),
    'update-overlays':('Update Overlays','Update Overlays','Updating'),
    'overlay-update-report':('Review Overlay Update','Fix','Fixing'),
    'repair-overlay-records':('Review Overlay Repair','Repair','Repairing'),
    'storage':('Review App Storage','Clear','Clearing'),
}


# Windows OperationDialog: one generic caption while packages are staged and games are checked.
PREPARING_CAPTION='Downloading packages/files…'

class OperationStep(Gtk.Box):
    """One layout for every per-game step (checking and progress).

    Accent-stroked poster on the left; on the right the "Installing 3 of 20"
    counter, the game in its accent, the current phase and the progress bar.
    """
    POSTER=(96,144)

    def __init__(self):
        super().__init__(spacing=24,valign=Gtk.Align.CENTER)
        self.add_css_class('operation-step')
        self.frame=Gtk.Frame(valign=Gtk.Align.CENTER)
        self.frame.add_css_class('progress-poster-frame')
        self.frame.set_overflow(Gtk.Overflow.HIDDEN)
        self.poster=CoverPicture(content_fit=Gtk.ContentFit.COVER,can_shrink=True)
        self.poster.cover_width,self.poster.cover_ratio=self.POSTER[0],2/3
        self.poster.set_size_request(*self.POSTER)
        self.frame.set_child(self.poster)
        self.append(self.frame)
        text=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=4,hexpand=True,valign=Gtk.Align.CENTER)
        self.counter=label('Preparing…','dim-label')
        self.counter.add_css_class('caption')
        self.count=StepCount()
        self.title=label('','job-title')
        self.title.add_css_class('title-3')
        self.title.set_wrap(False);self.title.set_ellipsize(Pango.EllipsizeMode.END)
        self.phase=label('','dim-label')
        self.phase.set_wrap(False);self.phase.set_ellipsize(Pango.EllipsizeMode.END)
        self.bar=Gtk.ProgressBar(margin_top=8)
        for widget in (self.counter,self.title,self.phase,self.bar):text.append(widget)
        self.append(text)
        self.game=None
        self.determinate=False
        GLib.timeout_add(100,self._pulse)

    def _pulse(self):
        if self.get_root() is None and self.game is not None:return False
        if not self.determinate:self.bar.pulse()
        return True

    def complete(self):
        self.determinate=True;self.bar.set_fraction(1.0)

    def show(self,verb,game,index,total,phase,fraction=None):
        """A step; until it is counted the bar stays indeterminate, then uncounted sub-steps only update the phase."""
        shown=self.count.next(verb,index,total,fraction)
        self.counter.set_text(f'{verb} {shown[0]} of {shown[1]}' if shown else 'Preparing…')
        if phase:self.phase.set_text(str(phase).rstrip('.…')+'…')
        if shown:
            self.determinate=True
            self.bar.set_fraction(shown[2])
        else:
            self.determinate=False
        if game is not None and game is not self.game:
            self.game=game
            self.title.set_text(game['name'])
            path=poster_art_path(game) or capsule_art_path(game)
            try:self.poster.set_paintable(Gdk.Texture.new_from_filename(path) if path else None)
            except Exception:self.poster.set_paintable(None)
            # No artwork: no empty outlined box; the text takes the room.
            self.frame.set_visible(self.poster.get_paintable() is not None)
            return True
        return False

    def complete(self):
        self.determinate=True;self.bar.set_fraction(1.0)


class OperationFlow:
    """Presets → Checking → Review → Progress → Done in one dialog.

    The dialog never closes between stages. Cancel sits at the start of its
    header bar and the action verb at the end, as in other GNOME dialogs.
    Nothing is written until the review is confirmed.
    """

    def __init__(self,owner,operation,games,title=None):
        self.owner=owner
        self.operation=operation
        self.games=list(games)
        words=OPERATION_WORDS.get(operation,OPERATION_WORDS['reset'])
        self.review_title=title or words[0]
        self.verb,self.progress_verb=words[1],words[2]
        self.stage=None
        self.step_phase='review'
        self.includes_presets=False
        self.content_width=620
        self.review=None
        self.on_confirm=None
        self.accent=None
        self.dialog=PresentationDialog(owner,title=self.review_title,content_width=self.content_width)
        self.dialog.add_css_class('modal-panel')
        self.dialog.add_css_class('operation-flow')
        if len(self.games)==1:self.dialog.add_css_class('operation-single-game')
        self.dialog.connect('closed',self._closed)
        self.dialog.connect('close-attempt',lambda *_:self.cancel())
        toolbar=Adw.ToolbarView()
        toolbar.set_top_bar_style(Adw.ToolbarStyle.RAISED)
        self.header=Adw.HeaderBar(show_start_title_buttons=False,show_end_title_buttons=False)
        self.header.set_title_widget(Adw.WindowTitle(title=self.review_title))
        self.cancel_button=Gtk.Button(label='Cancel')
        self.cancel_button.connect('clicked',lambda *_:self.cancel())
        self.primary=Gtk.Button(label=self.verb,sensitive=False)
        self.primary.add_css_class('suggested-action')
        self.primary.connect('clicked',lambda *_:self._primary_clicked())
        self.steps=Gtk.Box(spacing=12,margin_start=12,margin_end=12,margin_top=4,margin_bottom=4)
        self.steps.add_css_class('operation-steps')
        self.steps.update_property([Gtk.AccessibleProperty.LABEL],['Operation steps'])
        self.header.pack_end(self.steps)
        toolbar.add_top_bar(self.header)
        # Actions sit along the bottom: Cancel, then the action, right aligned.
        actions=Gtk.Box(spacing=12,halign=Gtk.Align.END)
        actions.add_css_class('operation-actions')
        actions.set_margin_start(24);actions.set_margin_end(24);actions.set_margin_top(4);actions.set_margin_bottom(24)
        actions.append(self.cancel_button)
        actions.append(self.primary)
        toolbar.add_bottom_bar(actions)
        self.actions=actions
        self.toolbar=toolbar
        self.content=None
        self.dialog.set_child(toolbar)
        self.closed=False
        # One modal at a time, as open_panel() does.
        if owner.dialog is not None:owner.dialog.force_close()
        owner.operation_flow=self
        owner.dialog=self.dialog
        self.dialog.present(owner)

    # ---------- helpers ----------

    def _page(self,name,child):
        if name=='presets':
            self.includes_presets=True
            self.step_phase='presets'
        elif name in ('checking','review'):
            self.step_phase='review'
        elif name=='progress' or (name=='working' and self.stage=='review'):
            self.step_phase='apply'
        if name!='done':self._show_steps()
        self.toolbar.set_reveal_top_bars(name!='done')
        self.content_width={
            'presets':820,'review':760 if self.operation=='report' else 680,'done':500,
        }.get(name,620)
        self.content=child
        self.toolbar.set_content(child)
        self.dialog.set_content_width(self.content_width)
        self.stage=name
        self._fit(child,self.content_width)
        GLib.idle_add(self._fit,child,self.content_width)

    def _show_steps(self):
        action={'update-dlss':'Update DLSS','uninstall':'Restore files'}.get(self.operation,self.verb)
        review_games=self.games or self.operation in ('install','repair','uninstall','update-dlss','nr-addons','remove-nr-addons')
        steps=[('review','Review games' if review_games else 'Review changes'),('apply',action)]
        if self.includes_presets:steps.insert(0,('presets','Presets'))
        while (item:=self.steps.get_first_child()) is not None:self.steps.remove(item)
        for number,(phase,title) in enumerate(steps,1):
            item=Gtk.Box(spacing=6)
            numeral=Gtk.Label(label=str(number))
            numeral.add_css_class('operation-step-number')
            caption=label(title)
            if phase==self.step_phase:
                item.add_css_class('operation-current')
                caption.update_property([Gtk.AccessibleProperty.DESCRIPTION],['Current step'])
            else:
                caption.add_css_class('dim-label')
            item.append(numeral)
            item.append(caption)
            self.steps.append(item)

    def _fit(self,child,width):
        """Size the dialog to the current stage, within the window."""
        if self.closed or self.content is not child:return False
        bars=self.actions.measure(Gtk.Orientation.VERTICAL,width)[1]
        if self.stage!='done':bars+=self.header.measure(Gtk.Orientation.VERTICAL,width)[1]
        content=child.measure(Gtk.Orientation.VERTICAL,width)[1]
        if isinstance(child,Gtk.ScrolledWindow) and child.get_child() is not None:
            content=child.get_child().measure(Gtk.Orientation.VERTICAL,width)[1]
        limit=max(320,self.owner.get_height()-96)
        self.dialog.set_content_height(min(limit,bars+content))
        return False

    def _rows_scroll(self,listing,visible=5):
        """At most five complete rows show; the rest scroll."""
        scroll=Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,propagate_natural_height=True)
        scroll.set_child(listing)
        def cap(*_):
            rows=[];row=listing.get_first_child()
            while row:rows.append(row);row=row.get_next_sibling()
            last=rows[min(visible,len(rows))-1] if rows else None
            ok,bounds=last.compute_bounds(listing) if last is not None and last.get_height()>0 else (False,None)
            if ok:
                # The fifth row's lower edge, including the list's own border.
                height=round(bounds.get_y()+bounds.get_height())+(1 if len(rows)<=visible else 0)
            else:
                width=max(320,listing.get_width() or 560)
                height=sum(r.measure(Gtk.Orientation.VERTICAL,width)[1] for r in rows[:visible])+2
            if scroll.get_max_content_height()==height==scroll.get_min_content_height():return False
            # Minimum as well as maximum: a long Needs attention list below must not
            # squeeze the ready rows down to one (GTK keeps min <= max at each step).
            if height>=max(scroll.get_max_content_height(),0):
                scroll.set_max_content_height(height);scroll.set_min_content_height(height)
            else:
                scroll.set_min_content_height(height);scroll.set_max_content_height(height)
            if self.content is not None:self._fit(self.content,self.dialog.get_content_width())
            return False
        cap()
        GLib.idle_add(cap)
        GLib.timeout_add(120,cap)
        for row in [listing.get_row_at_index(i) for i in range(visible)]:
            if isinstance(row,Adw.ExpanderRow):row.connect('notify::expanded',lambda *_:GLib.idle_add(cap))
        return scroll

    def _title(self,text,subtitle=''):
        self.dialog.set_title(text)
        heading=self.header.get_title_widget()
        heading.set_title(text)
        heading.set_subtitle(subtitle)

    def _body(self):
        body=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=16)
        margins(body,24)
        # The action bar below brings its own spacing.
        body.set_margin_bottom(16)
        return body

    def _set_accent(self,game):
        accent=self.owner._ensure_game_accent(game) if game else None
        if accent==self.accent:return
        if self.accent:self.dialog.remove_css_class(self.accent)
        self.accent=accent
        if accent:self.dialog.add_css_class(accent)

    def _primary_clicked(self):
        if self.stage=='presets' and self.on_continue:self.on_continue()
        elif self.stage=='review' and self.on_confirm:self.on_confirm(self.review)
        elif self.stage=='done':self.dialog.force_close()

    def _closed(self,*_):
        self.closed=True
        if self.stage=='checking' and getattr(self.owner,'operation_cancel',None) is not None:
            self.owner.operation_cancel.set()
        if self.accent:self.dialog.remove_css_class(self.accent)
        if getattr(self.owner,'operation_flow',None) is self:self.owner.operation_flow=None
        if self.owner.dialog is self.dialog:self.owner.dialog=None
        if getattr(self,'rescan_on_close',False) or (self.stage=='done' and getattr(self,'rescan',False)):self.owner.scan()

    def cancel(self):
        owner=self.owner
        if self.stage=='progress':
            cancel=getattr(owner,'operation_cancel',None)
            if cancel is not None and self.cancel_button.get_sensitive():
                cancel.set()
                self.cancel_button.set_label('Cancelling…')
                self.cancel_button.set_sensitive(False)
                self.step.phase.set_text('Finishing safely, then undoing changes…')
            return
        if self.stage=='checking' and getattr(owner,'operation_cancel',None) is not None:
            owner.operation_cancel.set()
        self.dialog.force_close()

    # ---------- stages ----------

    def show_presets(self,tuning,on_continue):
        """Install only: tune presets, then Cancel or Continue."""
        self.on_continue=on_continue
        self._title('Install Features','Choose presets. You can adjust them later.')
        body=self._body()
        body.append(tuning)
        self.primary.set_label('Continue')
        self.primary.set_sensitive(True)
        scroll=Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,vexpand=True)
        scroll.set_child(body)
        self._page('presets',scroll)
        def refit():
            if self.closed or self.stage!='presets':return False
            # Re-measure after responsive columns and expanders have laid out.
            # The initial vertical measurement must not leave a tall blank dialog.
            self._fit(scroll,min(self.content_width,max(320,self.owner.get_width()-48)))
            return True
        GLib.timeout_add(100,refit)

    def show_checking(self):
        """Preparing, as on Windows: shared packages are staged and every target is checked; nothing is written yet."""
        self._title('Preparing')
        body=self._body()
        self.step=OperationStep()
        self.step.show('Preparing',self.games[0] if self.games else None,0,len(self.games),PREPARING_CAPTION,0)
        self._set_accent(self.step.game)
        body.append(self.step)
        self.primary.set_visible(False)
        self.cancel_button.set_visible(True)
        self._page('checking',body)

    def checking_event(self,event):
        if event.get('phase')!='review-check':return
        game=next((g for g in self.games if g['name']==event.get('game')),None)
        total=event.get('total') or len(self.games)
        if self.step.show('Preparing',game,max(0,event.get('checked',0)-1),total,PREPARING_CAPTION,event.get('checked',0)/max(1,total)):
            self._set_accent(game)

    def show_review(self,review,on_confirm,details=None,enabled=True,trust=None,note=None,extra=None,report=False):
        """N games ready, Needs attention · N, then the verb."""
        if self.stage=='checking' and getattr(self,'step',None) is not None:self.step.complete()
        self.primary.set_visible(True)
        self.review=review
        self.on_confirm=on_confirm
        owner=self.owner
        self._title(review.get('title') if review.get('title','').startswith('Review') else self.review_title)
        self._set_accent(None)
        body=self._body()
        count=len(review.get('rows',[]))
        summary=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=4)
        summary.append(label(review['summary'] if report else f"{count} game{'s' if count!=1 else ''} ready" if count else 'Nothing ready yet','title-2'))
        line=' · '.join(details or [self.verb])
        if not report:summary.append(label(line,'dim-label'))
        body.append(summary)
        if review.get('rows'):
            listing=Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
            listing.add_css_class('boxed-list');listing.add_css_class('review-list')
            for item in review['rows']:
                game=item.get('art') or owner.review_game(item['name'],item.get('game'))
                detail=user_messages.friendly_status(item.get('detail',''))
                if 'badge' in item:
                    # Rows that are not per-game changes (artwork roles) state their own status.
                    listing.append(owner.review_entry(item['name'],detail,game,item['badge']))
                else:
                    listing.append(owner.review_entry(item['name'],item.get('subtitle') or 'Ready to '+self.verb.lower(),game,'Ready',detail or None))
            body.append(self._rows_scroll(listing))
        blocked=review.get('blocked',[])
        if blocked:
            caption='Skipped' if self.operation=='update' else 'Needs attention'
            body.append(label(f'{caption} · {len(blocked)}','heading'))
            skipped=Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
            skipped.add_css_class('boxed-list');skipped.add_css_class('review-list')
            for item in blocked:
                skipped.append(owner.review_entry(item['name'],user_messages.friendly_error(item['reason']),
                    owner.review_game(item['name'],item.get('game')),item.get('badge','Skipped'),
                    None if report else str(item['reason']),icon='dialog-warning-symbolic'))
            body.append(self._rows_scroll(skipped,visible=3) if report else skipped)
            if not report and any('baseline' in str(item['reason']).lower() for item in blocked):
                previous=Gtk.Button(label='Previous Changes',halign=Gtk.Align.START)
                previous.connect('clicked',lambda *_:(self.dialog.force_close(),owner.show_undo()))
                body.append(previous)
        if not count and not report:
            body.append(label('There are no games ready for this change. Check the messages above for your next step.','dim-label'))
        if extra is not None:body.append(extra)
        if note:
            hint=label(note,'dim-label');body.append(hint)
        trusted=Gtk.CheckButton(label=trust) if trust else None
        if trusted is not None:body.append(trusted)
        if not report:
            footer=label('Preview mode · all file changes are disabled.' if owner.options.demo else 'Your files will only change after you review and confirm.','dim-label')
            footer.add_css_class('caption')
            body.append(footer)
        scroll=Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,vexpand=True)
        scroll.set_child(body)
        self.primary.set_label(self.verb)
        ready=(report or bool(count)) and enabled
        self.primary.set_sensitive(ready and trusted is None)
        # Where the engine asks for trust, the action waits for the checkbox.
        if trusted is not None:trusted.connect('toggled',lambda box:self.primary.set_sensitive(ready and box.get_active()))
        self.cancel_button.set_label('Done' if report else 'Cancel' if count else 'Close')
        if report:self.primary.set_visible(ready)
        self._page('review',scroll)

    def show_working(self,text,cancellable=False):
        """Checking or working without per-game steps (tools, recovery, reports)."""
        if self.stage=='review':self.dialog.set_can_close(False)
        body=self._body()
        body.set_valign(Gtk.Align.CENTER)
        line=Gtk.Box(spacing=16,halign=Gtk.Align.CENTER)
        line.append(Adw.Spinner(width_request=32,height_request=32))
        self.working_label=label(text)
        self.working_label.set_valign(Gtk.Align.CENTER)
        line.append(self.working_label)
        body.append(line)
        body.set_margin_top(36);body.set_margin_bottom(36)
        self.primary.set_visible(self.stage in (None,'checking'))
        self.primary.set_sensitive(False)
        self.cancel_button.set_visible(cancellable)
        self._page('working',body)

    def show_progress(self,total):
        self.dialog.set_can_close(False)
        self._title(self.review_title.replace('Review ','',1))
        body=self._body()
        self.step=OperationStep()
        first=next((g for g in self.games if any(r['name']==g['name'] for r in (self.review or {}).get('rows',[]))),self.games[0] if self.games else None)
        self.step.show(self.progress_verb,first,0,total,'Starting')
        self._set_accent(first)
        body.append(self.step)
        self.total=total
        self.primary.set_visible(False)
        self.cancel_button.set_label('Cancel')
        self.cancel_button.set_sensitive(True)
        self._page('progress',body)

    def progress_event(self,event):
        game=next((g for g in self.games if g['name']==event.get('game')),None)
        total=event.get('total') or self.total
        index=max(0,int(event.get('current',1))-1) if 'current' in event else self.games.index(game) if game in self.games else 0
        if self.step.show(self.progress_verb,game,index,total,user_messages.friendly_status(event.get('label','')),event.get('fraction')):
            self._set_accent(game)

    def finalizing(self):
        """The engine is committing; a late Cancel can no longer undo."""
        self.cancel_button.set_sensitive(False)
        if not getattr(self.owner,'operation_cancel',None) or not self.owner.operation_cancel.is_set():
            self.step.phase.set_text('Finishing file management…')

    def show_done(self,success,message,title=None,technical=None):
        if getattr(self,'step',None) is not None and self.stage=='progress' and success:self.step.complete()
        self.dialog.set_can_close(True)
        self._set_accent(None)
        heading=title or ('Done' if success else 'Could not finish')
        self._title(heading)
        page=Adw.StatusPage(
            icon_name='object-select-symbolic' if success else 'dialog-warning-symbolic',
            title=heading,
            description=str(message),
        )
        page.add_css_class('compact')
        page.add_css_class('operation-done' if success else 'operation-failed')
        if technical:
            details=self.owner.details_button(technical)
            details.set_halign(Gtk.Align.CENTER)
            page.set_child(details)
        self.cancel_button.set_visible(False)
        self.primary.set_visible(True)
        self.primary.set_label('Done')
        self.primary.add_css_class('operation-done-button')
        self.primary.set_sensitive(True)
        self._page('done',page)


class LibraryGameItem(GObject.Object):
    """ColumnView model wrapper around one mutable game dictionary."""

    name=GObject.Property(
        type=str,
        default='',
    )

    location=GObject.Property(
        type=str,
        default='',
    )

    status=GObject.Property(
        type=str,
        default='',
    )

    features=GObject.Property(
        type=str,
        default='',
    )

    def __init__(self,game):
        super().__init__()

        self.game=game

        self.name=str(
            game.get(
                'name',
                '',
            )
        ).casefold()

        self.location=(
            str(
                game.get(
                    'source',
                    '',
                )
            )
            +' '
            +str(
                game.get(
                    'game',
                    '',
                )
            )
        ).casefold()

        if game.get('blocked'):
            status='2 unavailable'
        elif game.get('installed'):
            status='0 installed'
        else:
            status='1 available'

        self.status=status

        self.features=str(
            game.get(
                'profile',
                '',
            )
        ).casefold()


class Window(Adw.ApplicationWindow):
    def apply_display_preferences(self):
        self.presentation_scale=1.0
        dialog=getattr(self,'dialog',None)
        if getattr(dialog,'_scaled_child',None):dialog._scaled_child.set_factor(1.0)

    def set_big_picture_ui(self,enabled):
        global COUCH_MODE
        self.settings['big_picture_ui']=bool(enabled)
        self.settings['input_mode']='couch' if enabled else 'desktop'
        COUCH_MODE=self.settings['input_mode']
        if not self.options.demo:library_media.save_settings(self.service.config,self.settings)
        GLib.idle_add(lambda:(self.set_input_surface(bool(enabled)),False)[1])

    def set_display_preference(self,key,value):
        self.settings[key]=value
        if not self.options.demo:library_media.save_settings(self.service.config,self.settings)
        self.apply_display_preferences()


    def game_status_label(self,game):
        return library_display_test_status(game)

    def __init__(self,application,options):
        super().__init__(application=application,title='rtxForge',default_width=1280,default_height=820)
        self.options=options;self.service=DesktopService(options.provider)
        self.settings=dict(library_media.DEFAULTS) if options.demo else library_media.load_settings(self.service.config)
        if not options.demo and self.settings.get('overlay_helper',True):
            # The in-game panel helper is optional: a failure here must never
            # stop the window from opening.
            try:
                import flatpak_host
                if flatpak_host.sandboxed():
                    # The sandbox cannot see game processes: the panel is hosted by the
                    # helper service on the host, which this starts (and keeps current).
                    import desktop_install
                    report=lambda text:GLib.idle_add(lambda:(hasattr(self,'overlay') and self.toast(text),False)[1])
                    threading.Thread(target=start_host_helper,args=(desktop_install.data_root()/'systemd/user',report),daemon=True,name='panel-helper').start()
                else:
                    from linux_overlay_host import Host
                    from storage import storage
                    engine=__import__('engine_bridge').module(self.service.config)
                    def save_panel_preferences(changes):
                        fresh=library_media.load_settings(self.service.config);fresh.update(changes)
                        library_media.save_settings(self.service.config,fresh);self.settings.update(fresh)
                    self.overlay_host=Host(storage(self.service.config),lambda:dict(self.settings),engine.STATE_ROOT,engine=engine,save_settings=save_panel_preferences)
                    application.connect('shutdown',lambda *_:self.overlay_host.stop.set())
                    threading.Thread(target=self.overlay_host.run,daemon=True,name='proton-panel').start()
            except Exception:
                print('In-game panel helper unavailable:',file=sys.stderr);traceback.print_exc()
        set_button_glyphs(self.settings.get('button_glyphs',True))
        global COUCH_MODE
        COUCH_MODE=self.settings.get('input_mode','auto') if self.settings.get('big_picture_ui',True) else 'desktop'

        # Demo/smoke modes are deliberately write-disabled and must not
        # require the real Bazzite Games mount merely to construct the UI.
        #
        # Use the same legacy values already owned by library_media rather
        # than importing the transaction engine, whose initialization
        # intentionally verifies the configured Btrfs storage mount.
        if options.demo:
            self.strength_presets={
                name:{
                    'nr':nr,
                    'sharpness':library_media.LEGACY_SHARPENING_STRENGTH[name],
                }
                for name,nr in library_media.LEGACY_NR_STRENGTH.items()
            }
        else:
            self.strength_presets=__import__('engine_bridge').module(
                self.service.config
            ).NR_STRENGTH_PRESETS

        if not self.settings.get('compact_header_chosen'):self.settings['compact_header']=True
        self.strength_names=tuple(self.strength_presets);self.multiplier_values=('auto',0,2,3,4,5,6)
        self.settings['enable_effects']=True;self.settings.setdefault('dark',True);self.hardware_info={'ready':True,'gpu':'Preview GPU','reason':'Preview mode'} if options.demo else None;self.games=[];self.cards={};self.selected_game_ids=set();self.mode='mfg-only';self.filter='available'
        self.pending_app_update=None
        self.app_update_running=False
        self.app_update_applying=False
        self.app_update_close_allowed=False
        self.app_update_next_check=0
        self.app_update_status='Checks automatically and installs when you close rtxForge.'
        self.busy=False;self.task_kind='';self.pending=None;self.cancel_art=threading.Event();self.log=[];self.dialog=None;self.review=None;self.action_buttons=[]
        self.connect('close-request',self.close_request)
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK if self.settings['dark'] else Adw.ColorScheme.FORCE_LIGHT)
        global THEME_MODE, DESKTOP_ACCENT_SOURCE, DESKTOP_CUSTOM_ACCENT
        DESKTOP_ACCENT_SOURCE=self.settings['desktop_accent_source']
        DESKTOP_CUSTOM_ACCENT=self.settings['desktop_accent_color']
        style=Adw.StyleManager.get_default()
        if style.find_property('accent-color-rgba'):
            handler=style.connect('notify::accent-color-rgba',lambda *_:apply_brand_accent() if DESKTOP_ACCENT_SOURCE=='system' else None)
            self.connect('destroy',lambda *_:style.disconnect(handler))
        THEME_MODE=(self.settings.get('theme') or ('dark' if self.settings['dark'] else 'light'))
        self.settings['dark']=THEME_MODE!='light'
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK if self.settings['dark'] else Adw.ColorScheme.FORCE_LIGHT)
        apply_neutral_palette()
        apply_corner_style(self.settings.get('corner_style','system'))
        self.overlay=Adw.ToastOverlay();self.overlay.add_css_class('forge-toasts');self.set_content(self.overlay)
        if not options.demo:GLib.timeout_add_seconds(3,self.check_overlay_refresh)
        stage=Gtk.Overlay();self.overlay.set_child(stage)
        outer=Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        outer.add_css_class('forge-window-surface')
        # Sidebar navigation (Library, Presets, Packages, Extras) beside the
        # page content, as a libadwaita split view.
        self.split=Adw.OverlaySplitView(min_sidebar_width=196,max_sidebar_width=236,sidebar_width_fraction=0.17)
        self.split.add_css_class('forge-split')
        self.split.set_content(outer)
        stage.set_child(self.split)
        header=Adw.HeaderBar()

        # Keep the native headerbar/window controls, but leave the
        # center visually empty. The product identity lives in the hero.
        header.set_title_widget(
            Gtk.Box()
        )

        # Native GNOME-style application menu.
        #
        # Refresh and Add Folder retain their previous busy-state
        # sensitivity through stored Gio.SimpleAction objects.
        self.refresh_action=Gio.SimpleAction.new(
            'refresh-library',
            None,
        )
        self.refresh_action.connect(
            'activate',
            lambda *_:self.scan(),
        )
        self.add_action(
            self.refresh_action
        )

        select_view=Gio.SimpleAction.new('select-all-view',None)
        select_view.connect('activate',lambda *_:self.select_all(not bool(self.selected_game_ids)))
        self.add_action(select_view)
        remove_selected=Gio.SimpleAction.new('remove-selected',None)
        remove_selected.connect('activate',lambda *_:self.confirm_remove_games(self.selected_games()))
        self.add_action(remove_selected)
        removed_games=Gio.SimpleAction.new('removed-games',None)
        removed_games.connect('activate',lambda *_:self.show_removed_games())
        self.add_action(removed_games)

        self.add_folder_action=Gio.SimpleAction.new(
            'add-game-folder',
            None,
        )
        self.add_folder_action.connect(
            'activate',
            lambda *_:self.choose_folder(),
        )
        self.add_action(
            self.add_folder_action
        )

        activity_action=Gio.SimpleAction.new(
            'activity',
            None,
        )
        activity_action.connect(
            'activate',
            lambda *_:self.show_activity(),
        )
        self.add_action(
            activity_action
        )

        settings_action=Gio.SimpleAction.new(
            'settings',
            None,
        )
        settings_action.connect(
            'activate',
            lambda *_:self.show_settings(),
        )
        self.add_action(
            settings_action
        )

        for action_name,callback in [('about',self.show_about),('extras',lambda *_:self.show_page('extras')),('reports',self.show_reports),('packages',lambda *_:self.show_page('packages')),('classic-ui',lambda *_:self.set_ui_mode('classic')),('new-ui',lambda *_:self.set_ui_mode('new')),('compact-header',self.toggle_compact_header),('game-mode',self.enter_game_mode)]:
            action=Gio.SimpleAction.new(action_name,None);action.connect('activate',callback);self.add_action(action)
        # Pages live in the sidebar; the primary menu keeps the rest.
        menu_actions=[
            ('Refresh Library','view-refresh-symbolic','win.refresh-library'),
            ('Add Game Folder','folder-new-symbolic','win.add-game-folder'),
            ('Game Mode','input-gaming-symbolic','win.game-mode'),
        ]
        # Standard primary menu: open-menu icon, F10 opens it.
        main_menu=Gtk.MenuButton(icon_name='open-menu-symbolic',primary=True,valign=Gtk.Align.CENTER)
        main_menu.set_tooltip_text(
            'Main Menu'
        )
        main_menu.update_property(
            [Gtk.AccessibleProperty.LABEL],
            ['Main Menu'],
        )
        menu_model=Gio.Menu()
        main_section=Gio.Menu()
        for caption,icon,action_name in menu_actions:
            # GNOME primary menus are plain text.
            main_section.append_item(Gio.MenuItem.new(caption,action_name))
        menu_model.append_section(None,main_section)
        about_section=Gio.Menu()
        for caption,action_name in (('Preferences','win.settings'),('Activity','win.activity'),('Reports','win.reports'),('About rtxForge','win.about')):
            about_section.append_item(Gio.MenuItem.new(caption,action_name))
        menu_model.append_section(None,about_section)
        menu_popover=Gtk.PopoverMenu.new_from_model(menu_model)
        main_menu.set_popover(menu_popover)
        self.main_menu=main_menu
        if gamescope_session():
            main_menu=button('☰',self.show_controller_menu,'flat')
            main_menu.set_tooltip_text('Main Menu')
            self.main_menu=main_menu


        outer.append(
            header
        )
        self.content_header=header
        self.page_history=[]
        self._navigating_back=False
        self.back_button=Gtk.Button(icon_name='go-previous-symbolic',tooltip_text='Back (Alt+Left)',sensitive=False)
        self.back_button.connect('clicked',lambda *_:self.navigate_back())
        header.pack_start(self.back_button)
        self.page_stack=Gtk.Stack(hexpand=True,vexpand=True,hhomogeneous=False,transition_type=Gtk.StackTransitionType.CROSSFADE,transition_duration=120)
        self.page_stack.connect('notify::visible-child-name',lambda *_:self.back_button.set_sensitive(self.current_page()=='game-details' or bool(self.page_history)))
        outer.append(self.page_stack)
        library_page=Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.page_stack.add_named(library_page,'library')
        top=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=8)
        top.add_css_class('forge-top-surface')
        self.dashboard_top=top
        margins(top,16)
        top.set_margin_top(0)
        # The Library side owns the shared seam spacing. Do not stack
        # another explicit gap beneath the dark dashboard.
        top.set_margin_bottom(8)
        self.header_revealer=Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN,transition_duration=220,reveal_child=True)
        self.header_revealer.set_child(top)
        library_page.append(self.header_revealer)
        hero=Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=16,
        )
        hero.add_css_class('hero')

        hero_reveal=Gtk.Revealer(
            transition_type=Gtk.RevealerTransitionType.SLIDE_UP,
            reveal_child=True,
            transition_duration=180,
        )
        hero_reveal.set_child(hero)
        top.append(hero_reveal)

        hero_top=Gtk.Box(
            spacing=12,
            hexpand=True,
            valign=Gtk.Align.CENTER,
        )
        hero_top.set_vexpand(False)
        hero.append(hero_top)

        self.dashboard_icon=make_brand_icon(128)
        self.dashboard_icon.set_valign(Gtk.Align.CENTER)
        self.dashboard_icon.set_halign(Gtk.Align.START)
        self.dashboard_icon.add_css_class(
            'dashboard-icon'
        )
        hero_top.append(self.dashboard_icon)

        # Keep the copy/actions assembly centered against the logo, but
        # bottom-align its two children to one another. This puts the
        # bulk-action buttons flush with the last line of hero metadata
        # instead of floating at the top of the hero.
        # Windows WrapRow: the actions wrap under the text when the page narrows.
        hero_copy_actions=Adw.WrapBox(
            child_spacing=12,
            line_spacing=12,
            hexpand=True,
            valign=Gtk.Align.CENTER,
        )
        hero_top.append(
            hero_copy_actions
        )

        title=Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=2,
            hexpand=True,
            valign=Gtk.Align.END,
        )
        hero_copy_actions.append(
            title
        )

        title.append(
            label(
                'GEFORCE / BUILT FOR LINUX',
                'eyebrow',
            )
        )

        title.append(
            label(
                'rtxForge',
                'hero-title',
            )
        )

        self.stats=label(
            'Finding your games…',
            'dim-label',
        )
        self.stats.set_margin_top(3)
        self.stats.set_wrap(True);self.stats.set_xalign(0)
        title.append(
            self.stats
        )

        self.hardware_label=label(
            'Preview mode · no game writes'
            if options.demo
            else 'Checking system hardware…',
            'card-meta',
        )
        self.hardware_label.set_wrap(True);self.hardware_label.set_xalign(0)
        title.append(
            self.hardware_label
        )

        bulk=Adw.WrapBox(
            child_spacing=12,
            line_spacing=8,
            valign=Gtk.Align.END,
            halign=Gtk.Align.END,
        )
        bulk.add_css_class(
            'dashboard-actions'
        )
        hero_copy_actions.append(
            bulk
        )

        self.install_all=icon_button(
            'Install Features',
            'folder-download-symbolic',
            lambda *_:self.launch_scoped('install'),
            'forge-primary',
        )
        bulk.append(self.install_all)

        self.uninstall_all=icon_button(
            'Restore Original Files',
            'edit-undo-symbolic',
            lambda *_:self.launch_scoped('uninstall'),
            'bulk-remove',
        )
        bulk.append(self.uninstall_all)
        update_dlss=icon_button('Update DLSS','network-transmit-receive-symbolic',lambda *_:self.update_dlss_games(self.selected_or_library()),'dlss-outline')
        self.update_dlss_button=update_dlss
        update_dlss.set_tooltip_text('Update older DLSS files in the selected games, or across the library')
        bulk.append(update_dlss)


        self.reset_all=icon_button(
            'Reset',
            'edit-undo-symbolic',
            self.discard_preset_changes,
        )
        self.apply_presets=icon_button('Apply to All','object-select-symbolic',lambda *_:self.apply_presets_to(self.configured_games(),entire=True),'suggested-action')
        # Reset belongs to Presets, not the file actions.

        tuning,self.tuning_widgets=self.tuning_controls(
            self.settings
        )
        tuning.set_hexpand(True)
        tuning.set_halign(Gtk.Align.FILL)
        tuning.set_margin_top(0)
        tuning.add_css_class('dashboard-tuning')

        self.strength_slider=(
            self.tuning_widgets['nr_strength']
        )

        self.operation_hide_source=0
        self.operation_revealer=Gtk.Revealer(
            transition_type=Gtk.RevealerTransitionType.SLIDE_UP,
            transition_duration=160,
            reveal_child=False,
            halign=Gtk.Align.CENTER,
            valign=Gtk.Align.END,
        )
        self.operation_revealer.set_margin_bottom(16)
        operation=Gtk.Box(spacing=9,valign=Gtk.Align.CENTER);operation.add_css_class('operation-bubble');self.operation_revealer.set_child(operation)
        self.operation_spinner=Gtk.Spinner();operation.append(self.operation_spinner)
        self.operation_icon=Gtk.Image.new_from_icon_name('object-select-symbolic');self.operation_icon.add_css_class('operation-complete');self.operation_icon.set_visible(False);operation.append(self.operation_icon)
        self.operation_status=label('');self.operation_status.set_max_width_chars(54);self.operation_status.set_ellipsize(Pango.EllipsizeMode.END);operation.append(self.operation_status)
        self.operation_elapsed=label('','dim-label');operation.append(self.operation_elapsed)
        self.operation_dismiss=Gtk.Button(icon_name='window-close-symbolic');self.operation_dismiss.add_css_class('operation-dismiss');self.operation_dismiss.set_tooltip_text('Dismiss');self.operation_dismiss.set_visible(False);self.operation_dismiss.connect('clicked',lambda *_:self.hide_operation_status());operation.append(self.operation_dismiss)
        # Background work shares the operation bubble while nothing you started is running,
        # in the same words as Windows and Game Mode (scripts/activity.py).
        import activity
        self.activity_line_shown=False
        self.activity_line=activity.Tracker(lambda message:GLib.idle_add(self.show_activity_line,message['text']))
        for key,widget in self.tuning_widgets.items():widget.connect('changed' if key=='mfg_multiplier' else 'value-changed',self.strength_changed)
        self.strength_changed()
        self.reset_all.set_tooltip_text('Discard unsaved preset changes.')
        self.install_all.set_tooltip_text('Review feature installation across every library before applying changes. Incompatible games are skipped.')
        self.uninstall_all.set_tooltip_text('Review restoration of recorded feature installs across every library. Your games remain installed.')
        controls=Gtk.Box(spacing=14)
        controls.add_css_class('control-pod')
        controls.add_css_class('mode-bar')
        controls.set_margin_top(0)

        hero.append(controls)
        profile_text=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=1,hexpand=True,valign=Gtk.Align.CENTER);controls.append(profile_text)
        profile_text.append(label('Features','heading'))
        self.profile_note=label('','dim-label');self.profile_note.add_css_class('mode-description');self.profile_note.set_ellipsize(Pango.EllipsizeMode.END);self.profile_note.set_lines(1);self.profile_note.set_max_width_chars(42);profile_text.append(self.profile_note)
        self.profile_group=Adw.ToggleGroup(homogeneous=True,valign=Gtk.Align.CENTER)
        self.profile_group.add_css_class('mode-selector')
        for mode,title in [('nr-only','NR Only'),('mfg-only','MFG Only'),('nr-mfg','NR + MFG')]:
            toggle=Adw.Toggle(name=mode,label=title,child=profile_label(mode,title));self.profile_group.add(toggle)
            if mode=='nr-only':self.nr_only=toggle;toggle.set_enabled(self.settings.get('runtime_provider',library_media.default_provider()) in ('skynizz','dlss-unlocked','custom'))
        controls.append(self.profile_group)
        self.profile_group.connect('notify::active-name',self.profile_changed)
        self.profile_group.set_active_name(self.settings.get('default_profile','mfg-only'));self.profile_changed(self.profile_group)

        # ------------------------------------------------------------
        # Compact sticky dashboard.
        #
        # The existing native HeaderBar is intentionally empty while
        # the full dashboard is on screen. Once that dashboard scrolls
        # away, this compact version occupies the same already-reserved
        # titlebar space.
        # ------------------------------------------------------------

        sticky_brand=Gtk.Box(
            spacing=8,
            valign=Gtk.Align.CENTER,
        )
        sticky_brand.set_size_request(-1,64)
        sticky_brand.add_css_class(
            'sticky-dashboard-brand'
        )

        self.sticky_brand_icon=sticky_brand_icon=make_brand_icon(48)
        sticky_brand_icon.set_valign(Gtk.Align.CENTER)
        sticky_brand_icon.add_css_class(
            'sticky-dashboard-app-icon'
        )
        sticky_brand.append(
            sticky_brand_icon
        )

        sticky_brand_title=label(
            'rtxForge',
            'sticky-dashboard-title',
        )
        sticky_brand_title.set_valign(Gtk.Align.CENTER)
        sticky_brand_title.set_wrap(
            False
        )
        sticky_brand_title.set_single_line_mode(
            True
        )
        sticky_brand.append(
            sticky_brand_title
        )

        # Compact mirror of Feature.
        self.sticky_profile_group=Adw.ToggleGroup(
            homogeneous=True,
            valign=Gtk.Align.CENTER,
        )
        self.sticky_profile_group.add_css_class(
            'sticky-mode-selector'
        )

        for mode,title_text in [
            ('nr-only','NR Only'),
            ('mfg-only','MFG Only'),
            ('nr-mfg','NR + MFG'),
        ]:
            compact_toggle=Adw.Toggle(
                name=mode,
                label=title_text,
            )

            if mode=='nr-only':
                compact_toggle.set_enabled(
                    self.settings.get(
                        'runtime_provider',
                        library_media.default_provider(),
                    )=='dlss-unlocked'
                )

            self.sticky_profile_group.add(
                compact_toggle
            )

        self.sticky_profile_group.set_active_name(
            self.profile_group.get_active_name()
            or 'mfg-only'
        )

        def sticky_profile_changed(
            group,
            *_,
        ):
            active=group.get_active_name()

            if (
                active
                and self.profile_group.get_active_name()!=active
            ):
                self.profile_group.set_active_name(
                    active
                )

        def primary_profile_changed(
            group,
            *_,
        ):
            active=group.get_active_name()

            if (
                active
                and self.sticky_profile_group.get_active_name()!=active
            ):
                self.sticky_profile_group.set_active_name(
                    active
                )

        self.sticky_profile_group.connect(
            'notify::active-name',
            sticky_profile_changed,
        )

        self.profile_group.connect(
            'notify::active-name',
            primary_profile_changed,
        )

        # The compact selector follows the busy/disabled state of the
        # canonical dashboard selector.
        self.sticky_profile_group.set_sensitive(
            self.profile_group.get_sensitive()
        )

        self.profile_group.connect(
            'notify::sensitive',
            lambda source,*_:
                self.sticky_profile_group.set_sensitive(
                    source.get_sensitive()
                ),
        )

        # Compact mirrors of the three library-wide dashboard actions.
        sticky_actions=Gtk.Box(
            spacing=12,
            valign=Gtk.Align.CENTER,
        )
        sticky_actions.add_css_class(
            'sticky-dashboard-actions'
        )

        self.sticky_install_all=icon_button(
            'Install Features',
            'folder-download-symbolic',
            lambda *_:self.launch_scoped('install'),
            'forge-primary',
        )

        self.sticky_remove_all=icon_button(
            'Restore Original Files',
            'edit-undo-symbolic',
            lambda *_:self.launch_scoped('uninstall'),
            'bulk-remove',
        )

        self.sticky_reset_all=icon_button(
            'Reset',
            'edit-undo-symbolic',
            self.apply_library_settings,
        )

        self.sticky_install_all.set_tooltip_text(
            'Install features across the Library'
        )

        self.sticky_remove_all.set_tooltip_text(
            'Restore original files for the selected games or Library'
        )

        self.sticky_reset_all.set_tooltip_text(
            'Reset managed settings across the Library'
        )

        sticky_actions.append(
            self.sticky_install_all
        )
        sticky_actions.append(
            self.sticky_remove_all
        )


        self.sticky_update_dlss=icon_button('Update DLSS','network-transmit-receive-symbolic',lambda *_:self.update_dlss_games(self.selected_or_library()),'dlss-outline')
        self.sticky_update_dlss.set_tooltip_text('Update older DLSS files in the selected games, or across the library')
        sticky_actions.append(self.sticky_update_dlss)

        # Mirror sensitivity from the canonical dashboard buttons so
        # this compact presentation never becomes a second source of
        # application state.
        for primary,compact in [
            (self.update_dlss_button,self.sticky_update_dlss),
            (
                self.install_all,
                self.sticky_install_all,
            ),
            (
                self.uninstall_all,
                self.sticky_remove_all,
            ),
            (
                self.reset_all,
                self.sticky_reset_all,
            ),
        ]:
            compact.set_sensitive(
                primary.get_sensitive()
            )

            primary.connect(
                'notify::sensitive',
                lambda source,*args,target=compact:
                    target.set_sensitive(
                        source.get_sensitive()
                    ),
            )

        # Reset All can become Apply Settings when dashboard defaults
        # have changed. Keep the compact button's wording synchronized.
        self.sticky_reset_all.text_label.set_text(
            self.reset_all.text_label.get_text()
        )

        self.reset_all.text_label.connect(
            'notify::label',
            lambda source,*_:
                self.sticky_reset_all.text_label.set_text(
                    source.get_text()
                ),
        )

        def make_sticky_revealer(child):
            revealer=Gtk.Revealer(
                transition_type=Gtk.RevealerTransitionType.CROSSFADE,
                transition_duration=140,
                reveal_child=False,
            )
            revealer.set_child(
                child
            )
            return revealer

        self.sticky_brand_revealer=make_sticky_revealer(
            sticky_brand
        )

        self.sticky_dashboard_revealer=make_sticky_revealer(
            self.sticky_profile_group
        )

        self.sticky_actions_revealer=make_sticky_revealer(
            sticky_actions
        )

        self._sticky_wanted=False
        def set_sticky_dashboard_visible(visible):
            self._sticky_wanted=visible
            self.sync_header_bar()

        # The brand (mark + wordmark) lives in the sidebar's header bar and
        # stays the same size on every page.
        self.sticky_brand_revealer.set_child(None)
        sticky_brand.set_margin_start(4)

        # Presets mode (Presets › Select games to apply presets) replaces the
        # Features selector and install actions with its own options.
        self.preset_summary=label('','dim-label')
        self.preset_summary.set_wrap(False)
        self.preset_summary.set_ellipsize(Pango.EllipsizeMode.NONE)
        self.preset_summary.set_valign(Gtk.Align.CENTER)
        preset_bar=Gtk.Box(spacing=8,valign=Gtk.Align.CENTER)
        preset_bar.add_css_class('sticky-dashboard-actions')
        self.preset_apply_selected=icon_button('Apply to Selected','object-select-symbolic',lambda *_:self.apply_presets_to(self.selected_games()),'suggested-action')
        self.preset_apply_selected.set_tooltip_text('Review the presets for the checked games')
        edit_presets=icon_button('Edit Presets','document-edit-symbolic',lambda *_:self.show_page('presets'))
        edit_presets.set_tooltip_text('Back to the Presets page')
        preset_done=Gtk.Button(label='Done',valign=Gtk.Align.CENTER)
        preset_done.set_tooltip_text('Leave presets mode')
        preset_done.connect('clicked',lambda *_:self.end_preset_selection())
        for widget in (self.preset_apply_selected,edit_presets,preset_done):
            preset_bar.append(widget)
        self.preset_bar_revealer=make_sticky_revealer(preset_bar)

        # Title area: the compact Features selector on the Library, the
        # presets summary in presets mode, and the page name elsewhere.
        # The Library's compact controls sit at the start of the header bar
        # so the bulk actions never squeeze them; other pages get a title.
        self.page_title=Adw.WindowTitle(title='Library',visible=False)
        self.header_title_stack=Gtk.Stack(hhomogeneous=False,vhomogeneous=False,transition_type=Gtk.StackTransitionType.CROSSFADE,transition_duration=140)
        self.header_title_stack.add_named(self.sticky_dashboard_revealer,'dashboard')
        self.header_title_stack.add_named(self.preset_summary,'presets')
        self.header_title_stack.add_named(Gtk.Box(),'page')
        self.header_title_stack.set_margin_start(6)
        # The header bar shrinks start widgets to their minimum when its
        # center is crowded; never let that truncate the mode labels.
        self.sticky_profile_group.set_size_request(self.sticky_profile_group.measure(Gtk.Orientation.HORIZONTAL,-1)[1],-1)

        self.sidebar_button=Gtk.ToggleButton(icon_name='open-menu-symbolic',visible=False)  # Windows TitlePaneToggle
        self.sidebar_button.set_tooltip_text('Show Sidebar')
        self.sidebar_button.update_property([Gtk.AccessibleProperty.LABEL],['Show Sidebar'])
        self.split.bind_property('show-sidebar',self.sidebar_button,'active',GObject.BindingFlags.BIDIRECTIONAL|GObject.BindingFlags.SYNC_CREATE)
        self.split.bind_property('collapsed',self.sidebar_button,'visible',GObject.BindingFlags.SYNC_CREATE)
        header.pack_start(
            self.sidebar_button
        )

        header.pack_start(
            self.header_title_stack
        )
        header.set_title_widget(
            self.page_title
        )

        header.pack_end(
            self.sticky_actions_revealer
        )
        header.pack_end(
            self.preset_bar_revealer
        )
        self.split.set_sidebar(self.build_sidebar(main_menu))
        # Narrower windows: header actions become icon buttons (their
        # tooltips keep the full names), then the sidebar folds away. The
        # labels follow the width directly: a breakpoint would also close
        # any open popover each time it applies.
        # Re-measure after the resize has been allocated (and on maximize/fullscreen).
        for prop in ('notify::default-width','notify::maximized','notify::fullscreened'):
            self.connect(prop,lambda *_:GLib.idle_add(self._header_density))
        self._header_density()
        GLib.idle_add(self._header_density)

        # Presets is its own page (sidebar), not part of the dashboard.
        self.page_stack.add_named(self.build_presets_page(tuning),'presets')
        self.settings['presets_hint_seen']=True

        # One Library toolbar row: title, filter, search, view, card size,
        # Select all (Clear while anything is selected), Refresh, Add folder.
        viewbar=Gtk.Box(
            spacing=8,
            valign=Gtk.Align.CENTER,
        )
        viewbar.add_css_class(
            'library-sticky-header'
        )

        # Balanced light-side inset at the dark/light seam.
        viewbar.set_margin_top(
            12
        )

        library_title=label('Library','library-page-title')
        library_title.set_valign(Gtk.Align.CENTER)
        library_title.set_margin_end(4)
        viewbar.append(library_title)

        filterbox=Gtk.Box()
        filterbox.add_css_class(
            'linked'
        )
        filterbox.add_css_class(
            'library-filter-group'
        )
        viewbar.append(
            filterbox
        )

        previous=None
        self.filter_buttons={}
        for name,key in [
            ('Available','available'),
            ('Installed','installed'),
            ('All','all'),
        ]:
            b=Gtk.ToggleButton(
                label=name
            )

            if previous:
                b.set_group(
                    previous
                )
            else:
                previous=b
                b.set_active(
                    True
                )

            b.connect(
                'toggled',
                self.filter_changed,
                key,
            )
            self.filter_buttons[key]=b
            filterbox.append(
                b
            )

        self.search=Gtk.SearchEntry(
            placeholder_text='Search library',
            hexpand=True,
        )
        self.search.set_size_request(180,-1)
        self.search.connect(
            'search-changed',
            lambda *_:self.filter_games(),
        )
        viewbar.append(
            self.search
        )

        viewbox=Gtk.Box()
        viewbox.add_css_class(
            'linked'
        )
        viewbar.append(
            viewbox
        )

        self.view_buttons={}
        first=None

        for title,key in (
            ('Posters','posters'),
            ('Wide capsules','capsules'),
            ('List','list'),
        ):
            toggle=Gtk.ToggleButton(
                icon_name={
                    'posters':'rtx-posters-symbolic',
                    'capsules':'view-grid-symbolic',
                    'list':'view-list-symbolic',
                }[key]
            )

            toggle.set_tooltip_text(
                title
            )

            toggle.update_property(
                [Gtk.AccessibleProperty.LABEL],
                [title],
            )

            toggle.add_css_class(
                'view-action'
            )

            if first:
                toggle.set_group(
                    first
                )
            else:
                first=toggle

            toggle.set_active(
                self.settings.get(
                    'library_view',
                    'posters',
                )==key
            )

            toggle.connect(
                'toggled',
                self.view_changed,
                key,
            )

            viewbox.append(
                toggle
            )

            self.view_buttons[
                key
            ]=toggle

        self.select_toggle=icon_button(
            'Select all',
            'selection-mode-symbolic',
            lambda *_:self.select_all(not bool(self.selected_game_ids)),
        )
        self.select_toggle.set_tooltip_text('Select every game in this view')

        # Windows LibraryCommands: labeled Rescan / Add folder, then a More menu.
        refresh=icon_button('Rescan','view-refresh-symbolic',lambda *_:None)
        refresh.set_action_name('win.refresh-library')
        refresh.set_tooltip_text('Rescan all library folders (F5)')
        add_folder=icon_button('Add folder','folder-new-symbolic',lambda *_:None)
        add_folder.set_action_name('win.add-game-folder')
        add_folder.set_tooltip_text('Add Game Folder')
        for widget in (self.select_toggle,refresh,add_folder):widget.add_css_class('flat');widget.add_css_class('library-command')
        self.library_commands=(self.select_toggle,refresh,add_folder)
        more_menu=Gio.Menu()
        more_menu.append('Select all','win.select-all-view')
        more_menu.append('Rescan','win.refresh-library')
        more_menu.append('Add library folder','win.add-game-folder')
        more_menu.append('Remove selected entries','win.remove-selected')
        more_menu.append('Removed games','win.removed-games')
        library_more=Gtk.MenuButton(icon_name='view-more-horizontal-symbolic',menu_model=more_menu,valign=Gtk.Align.CENTER)
        library_more.add_css_class('flat');library_more.set_tooltip_text('More')
        library_more.update_property([Gtk.AccessibleProperty.LABEL],['More library actions'])

        controls_surface=Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        controls_surface.add_css_class('forge-top-surface')
        controls_surface.set_margin_bottom(0)
        library_page.append(controls_surface)

        library_surface=Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=0,
            hexpand=True,
            vexpand=True,
        )
        library_surface.add_css_class('forge-library-surface')
        library_page.append(library_surface)

        viewbar.set_margin_start(16)
        viewbar.set_margin_end(16)
        self.library_viewbar=viewbar
        # Balance the two-tone panel seam:
        # dark dashboard bottom = 16px
        # light Library top     = 16px
        viewbar.set_margin_bottom(12)
        controls_surface.append(viewbar)
        # Windows LibraryTools: below 1000 px the filters, view, size and commands
        # move to a second row under the title and search.
        self.library_tools_row=Adw.WrapBox(child_spacing=8,line_spacing=8,visible=False)
        self.library_tools_row.add_css_class('library-tools-row')
        for edge in ('start','end'):getattr(self.library_tools_row,'set_margin_'+edge)(16)
        self.library_tools_row.set_margin_bottom(12)
        controls_surface.append(self.library_tools_row)
        self._library_layout=0

        # List mode uses a real Gtk.ColumnView. Its built-in
        # headers own sorting, resizing and column drag/reordering.

        scroll=Gtk.ScrolledWindow(
            vexpand=True,

            # This Library is horizontally responsive but never exposes
            # a horizontal scrollbar.
            #
            # NEVER is wrong for that contract: GTK lets the child
            # determine the ScrolledWindow's horizontal size, so a large
            # fixed-slot gallery can become the application's new minimum.
            #
            # EXTERNAL keeps the scrollbar hidden without making current
            # gallery content dictate the viewport/window width.
            hscrollbar_policy=Gtk.PolicyType.EXTERNAL,
        )
        self.library_scroll=scroll

        # Native overlay scrolling does not reserve a separate gutter.
        scroll.set_overlay_scrolling(
            True
        )

        # The gallery deliberately recalculates card geometry from the
        # visible viewport. Its current child requests must therefore
        # never become the minimum width of the application itself.
        #
        # This is what allows a window enlarged at 4K/maximized size to
        # shrink again before the next responsive layout pass.
        scroll.set_propagate_natural_width(
            False
        )
        scroll.set_min_content_width(
            1
        )

        self.column_view=self._build_library_column_view()

        self.column_scroll=Gtk.ScrolledWindow(
            vexpand=True,
            hscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
            vscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
        )
        self.column_scroll.set_margin_start(16)
        self.column_scroll.set_margin_end(16)
        self.column_scroll.set_overlay_scrolling(
            True
        )
        self.column_scroll.set_hexpand(
            True
        )
        self.column_scroll.set_halign(
            Gtk.Align.FILL
        )
        self.column_scroll.set_child(
            self.column_view
        )
        # Narrow lists drop Location, then Features; Game, Status and
        # Actions always stay.
        self.column_scroll.get_hadjustment().connect('notify::page-size',self._column_density_changed)

        self.library_stack=Gtk.Stack(
            hexpand=True,
            vexpand=True,
            transition_type=Gtk.StackTransitionType.NONE,
        )
        self.library_stack.add_named(
            scroll,
            'gallery',
        )
        self.library_stack.add_named(
            self.column_scroll,
            'list',
        )

        library_stage=Gtk.Overlay(
            vexpand=True
        )
        library_stage.set_margin_top(16)
        library_stage.set_margin_bottom(16)
        library_stage.set_child(
            self.library_stack
        )
        library_surface.append(
            library_stage
        )
        self.controller_hud=Gtk.Label(label='',visible=False,margin_top=6,margin_bottom=8)
        self.controller_hud.add_css_class('dim-label')
        library_surface.append(self.controller_hud)
        # Decorative top fade removed. The Library now begins
        # with ordinary physical spacing below its controls.
        def collapse_header(adj):
            if getattr(self,'_switching_library_view',False):return
            value=adj.get_value()
            can_collapse=(
                adj.get_upper()
                - adj.get_page_size()
                > 300
            )

            if (
                self.settings.get('compact_header',True) or getattr(self,'preset_selecting',False) or (value>120
                and can_collapse)
            ):
                hero_reveal.set_reveal_child(
                    False
                )

                # Do not leave the old dashboard surface painted behind
                # the sticky titlebar. This removes the residual hairline
                # between the HeaderBar and Library surface.
                self.header_revealer.set_reveal_child(
                    False
                )

                set_sticky_dashboard_visible(
                    True
                )
                top.set_margin_top(
                    0
                )
                top.set_margin_bottom(8)
                viewbar.add_css_class(
                    'stuck'
                )

            elif value<10:
                # Restore the full dashboard surface before revealing
                # its contents again.
                self.header_revealer.set_reveal_child(
                    True
                )

                hero_reveal.set_reveal_child(
                    True
                )
                set_sticky_dashboard_visible(
                    False
                )
                top.set_margin_top(0)
                top.set_margin_bottom(8)
                viewbar.remove_css_class(
                    'stuck'
                )
        self._collapse_library_header=collapse_header
        self._library_scroll_adjustment=scroll.get_vadjustment()
        scroll.get_vadjustment().connect(
            'value-changed',
            collapse_header,
        )

        self.flow=Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE,column_spacing=14,row_spacing=16,min_children_per_line=1,max_children_per_line=12,homogeneous=False,valign=Gtk.Align.START);margins(self.flow,18);self.flow.set_margin_top(0);self.flow.set_margin_bottom(0);scroll.set_child(self.flow)
        self.flow.add_css_class(
            'library-flow'
        )
        self.flow.set_hexpand(True)
        self.flow.set_halign(Gtk.Align.START)

        self._library_viewport_width=0
        self._library_resize_source=0

        scroll.get_hadjustment().connect(
            'notify::page-size',
            self._library_viewport_changed,
        )

        # Overlay scrollbar presence is driven by vertical content.
        # Re-solve the gallery when that content extent changes.
        scroll.get_vadjustment().connect(
            'notify::upper',
            self._library_vertical_extent_changed,
        )
        scroll.get_vadjustment().connect(
            'notify::page-size',
            self._library_vertical_extent_changed,
        )

        GLib.idle_add(
            self.update_library_spacing
        )

        # Kept for summaries elsewhere; the count lives in "Install Selected (N)".
        self.selected_label=label('0 selected', 'selection-count')
        # Artwork size, as on Windows: the window width decides how many
        # posters or capsules fit at this size.
        self.art_scale=Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL,75,150,5)
        self.art_scale.set_draw_value(False)
        self.art_scale.set_size_request(120,-1)
        self.art_scale.set_valign(Gtk.Align.CENTER)
        self.art_scale.set_value(self.library_art_scale())
        self.art_scale.set_tooltip_text('Artwork size')
        self.art_scale.update_property([Gtk.AccessibleProperty.LABEL],['Artwork size'])
        self.art_scale.add_css_class('library-art-scale')
        self.art_scale.connect('value-changed',self.art_scale_changed)
        self.art_scale.set_sensitive(self.settings.get('library_view','posters')!='list')
        self.size_button=self.art_scale
        for widget in (self.size_button,self.select_toggle,refresh,add_folder,library_more):
            viewbar.append(widget)
        self.library_filterbox=filterbox;self.library_viewbox=viewbox;self.library_more=library_more


        # Add the floating operation/status layer only after every normal
        # dashboard widget has been constructed. GtkOverlay paints this
        # final overlay above the library and selection footer.
        stage.add_overlay(
            self.operation_revealer
        )

        GLib.timeout_add(180,self.tick)
        GLib.timeout_add_seconds(30,self.poll_app_update)
        if options.demo:
            games=demo_games()

            for game in games:
                path=ROOT/'dist/demo-media'/((game['appid'] or 'forza')+'.json')

                if path.exists():
                    game.update(
                        __import__('json').loads(
                            path.read_text()
                        )
                    )

            if options.library_state_smoke:
                games=library_state_smoke_games(
                    games
                )

                self.settings[
                    'library_view'
                ]='list'

            self.show_games(
                games,
                False,
            )

            if options.library_state_smoke:
                GLib.timeout_add(
                    700,
                    self.library_state_smoke_ready,
                )
            else:
                for key in list(self.cards)[:3]:
                    self.cards[key]['check'].set_active(
                        True
                    )
        else:
            self.scan()
        if options.resize_smoke:
            GLib.timeout_add(
                900,
                self.resize_smoke_startup,
            )
        elif options.smoke_test:
            GLib.timeout_add(
                800,
                self.smoke_library,
            )
        elif options.live_smoke:
            GLib.timeout_add(
                800,
                self.live_smoke_startup,
            )

        import controller_input
        self.controller=controller_input.Controller()
        self.controller_source=GLib.timeout_add(40,self.poll_controller)
        classic_child=self.overlay.get_child();self.overlay.set_child(None)
        classic_child.add_css_class('forge-desktop')
        self.input_stack=Gtk.Stack(hhomogeneous=False,vhomogeneous=False)
        self.input_stack.add_named(classic_child,'desktop')
        self.overlay.set_child(self.input_stack)
        self.input_kind='keyboard'
        self.last_controller_input=0.0;self._pointer_origin=None
        self.set_input_surface(gamescope_session() and not getattr(self.options,'desktop_mode',False),wait_for_idle=True)
        if gamescope_session() and not options.demo:
            self.set_resizable(True)
            self.fullscreen()
        keys=Gtk.EventControllerKey();keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect('key-pressed',self.keyboard_input);self.add_controller(keys)
        pointer=Gtk.GestureClick();pointer.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        pointer.connect('pressed',lambda *_:self.set_input_kind('keyboard'));self.add_controller(pointer)
        self._canonical_library=self.overlay
        self._new_shell=None;self._new_stack=None
        initial=(getattr(options,'ui_mode',None) or 'classic') if options.demo else 'classic'
        self.set_ui_mode(initial,persist=False)
        if getattr(options,'game_mode',False) and not getattr(options,'desktop_mode',False):self.set_input_surface(True,wait_for_idle=True)
        GLib.idle_add(self._collapse_library_header,self._library_scroll_adjustment)

    # ---------------- NAVIGATION ----------------

    PAGES_WITH_TITLES=('presets','packages','extras')
    PAGES=(
        ('library','Library','input-gaming-symbolic'),
        ('presets','Presets','system-run-symbolic'),
        ('packages','Packages','drive-multidisk-symbolic'),
        ('extras','Extras','preferences-system-symbolic'),
    )

    def build_sidebar(self,menu):
        """The same sidebar as Settings and Game Details: brand, then the pages."""
        sidebar=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,vexpand=True)
        sidebar.add_css_class('settings-sidebar-surface')
        sidebar.add_css_class('forge-main-sidebar')
        # Brand: the logo mark (no platter) and the wordmark font, left aligned.
        header=Gtk.Box(spacing=10)
        header.add_css_class('settings-sidebar-header')
        header.add_css_class('forge-sidebar-brand')
        # The brand keeps its slot while hidden so nothing beside it shifts;
        # it fades and slides in once the Library hero is out of view.
        brand=Gtk.Box(spacing=10,hexpand=True)
        brand.add_css_class('forge-brand-reveal')
        self.sidebar_brand=brand
        mark=make_brand_icon(30)
        mark.set_valign(Gtk.Align.CENTER)
        brand.append(mark)
        title=label('rtxForge','forge-brand-title')
        title.set_wrap(False);title.set_valign(Gtk.Align.CENTER);title.set_hexpand(True)
        brand.append(title)
        header.append(brand)
        menu.set_valign(Gtk.Align.CENTER)
        menu.add_css_class('flat')
        header.append(menu)
        handle=Gtk.WindowHandle()
        handle.set_child(header)
        sidebar.append(handle)

        self.nav_list=Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE,vexpand=True,valign=Gtk.Align.FILL)
        self.nav_list.add_css_class('settings-navigation')
        self.nav_rows={}
        for key,title_text,icon in self.PAGES:
            row=Gtk.ListBoxRow()
            row.page=key
            content=Gtk.Box(spacing=12)
            content.append(Gtk.Image(icon_name=icon))
            nav_label=Gtk.Label(label=title_text,xalign=0,hexpand=True);content.append(nav_label)
            self.nav_labels=getattr(self,'nav_labels',[])+[nav_label];row.set_tooltip_text(title_text)
            row.set_child(content)
            self.nav_list.append(row)
            self.nav_rows[key]=row
        self.nav_list.select_row(self.nav_rows['library'])
        self.nav_list.connect('row-selected',lambda _list,row:row is not None and self.show_page(row.page))
        sidebar.append(self.nav_list)
        # Windows NavigationView footer: Game Mode, Activity, Settings.
        footer=Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE,valign=Gtk.Align.END)
        footer.add_css_class('settings-navigation');footer.add_css_class('forge-nav-footer')
        for title_text,icon,action in (('Game Mode','input-gaming-symbolic','win.game-mode'),
                                       ('Activity','document-open-recent-symbolic','win.activity'),
                                       ('Settings','emblem-system-symbolic','win.settings')):
            row=Gtk.ListBoxRow(activatable=True);row.action=action
            content=Gtk.Box(spacing=12)
            content.append(Gtk.Image(icon_name=icon))
            nav_label=Gtk.Label(label=title_text,xalign=0,hexpand=True);content.append(nav_label)
            self.nav_labels=getattr(self,'nav_labels',[])+[nav_label];row.set_tooltip_text(title_text)
            row.set_child(content);footer.append(row)
        footer.connect('row-activated',lambda _list,row:self.activate_action(row.action,None))
        sidebar.append(footer)
        return sidebar

    def _header_density(self,*_):
        """Windows breakpoints (gui/breakpoints.py): navigation pane, header and Library toolbar."""
        # The requested width (what a resize asks for), not the current allocation:
        # a layout's own minimum width must never stop the window from shrinking into the next one.
        width=self.get_default_size()[0] if self.get_default_size()[0]>0 else self.get_width()
        if self.is_maximized() or self.is_fullscreen():width=self.get_width() or width
        scale=Gtk.Settings.get_default().get_property('gtk-xft-dpi')/(96*1024) if Gtk.Settings.get_default() else 1
        unit=max(1.0,scale)
        logical=width/unit
        # Navigation: expanded pane, compact icon rail, or hidden behind the menu button.
        mode=breakpoints.nav_mode(logical)
        if getattr(self,'_nav_mode',None)!=mode and hasattr(self,'split'):
            self._nav_mode=mode
            self.split.set_collapsed(mode=='minimal')
            compact=mode=='compact'
            self.split.add_css_class('nav-compact') if compact else self.split.remove_css_class('nav-compact')
            self.split.set_min_sidebar_width(64 if compact else 196);self.split.set_max_sidebar_width(64 if compact else 236)
            # Compact rail: icons only (tooltips keep the names), no wordmark.
            for nav_label in getattr(self,'nav_labels',()):nav_label.set_visible(not compact)
            if hasattr(self,'sidebar_brand'):self.sidebar_brand.set_visible(not compact)
        labels=logical>=1180
        for widget in (self.sticky_install_all,self.sticky_remove_all,self.sticky_update_dlss):
            if widget.text_label.get_visible()!=labels:widget.text_label.set_visible(labels)
        # Library toolbar follows the page width, as LibraryPage.ApplyLayout does.
        sidebar={'expanded':236,'compact':64}.get(getattr(self,'_nav_mode','expanded'),0)
        page=logical-sidebar
        commands=breakpoints.library_labels(page)
        for widget in getattr(self,'library_commands',()):
            if widget.text_label.get_visible()!=commands:widget.text_label.set_visible(commands)
        layout=breakpoints.library_layout(page)
        if hasattr(self,'library_tools_row') and layout!=self._library_layout:
            moving=(self.library_filterbox,self.library_viewbox,self.art_scale,*self.library_commands,self.library_more)
            target=self.library_tools_row if layout>0 else self.library_viewbar
            for widget in moving:
                parent=widget.get_parent()
                if parent is not None and parent is not target:parent.remove(widget);target.append(widget)
            self.library_tools_row.set_visible(layout>0)
            self._library_layout=layout
        if hasattr(self,'art_scale'):
            self.art_scale.set_visible(layout<2)
            self.art_scale.set_size_request(100 if layout==1 else 120,-1)
        if hasattr(self,'search'):self.search.set_size_request(160 if layout==0 else 0,-1)
        # Details hero actions follow the hero's own width (fit_hero_actions).
        # Phone: the dashboard drops the large mark and leads with the title.
        if hasattr(self,'dashboard_icon'):self.dashboard_icon.set_visible(layout<2)
        # Phone: only More stays; Select all / Rescan / Add folder are in its menu.
        for widget in getattr(self,'library_commands',()):widget.set_visible(layout<2)
        return False

    def current_page(self):
        stack=getattr(self,'page_stack',None)
        return stack.get_visible_child_name() if stack is not None else 'library'

    def navigate_back(self):
        if self.get_visible_dialog():return False
        current=self.page_stack.get_visible_child()
        if isinstance(current,EmbeddedDetails):
            current.close();self.sync_header_bar();return True
        if not self.page_history:return False
        self._navigating_back=True
        try:self.show_page(self.page_history.pop())
        finally:self._navigating_back=False
        self.back_button.set_sensitive(bool(self.page_history))
        return True

    def show_page(self,name):
        if name not in dict((key,title) for key,title,_icon in self.PAGES):return
        previous=self.current_page()
        if previous!=name and previous!='game-details' and not self._navigating_back:self.page_history.append(previous)
        # Presets mode belongs to the Library; any other page ends it.
        if name!='library' and getattr(self,'preset_selecting',False):self.end_preset_selection()
        if name=='packages':self.refresh_packages_page()
        elif name=='extras':self.refresh_extras_page()
        elif name=='presets':self.sync_presets_page()
        self.page_stack.set_visible_child_name(name)
        row=self.nav_rows.get(name)
        if row is not None and self.nav_list.get_selected_row() is not row:
            self.nav_list.select_row(row)
        self.page_title.set_title(dict((key,title) for key,title,_icon in self.PAGES)[name])
        if self.split.get_collapsed():self.split.set_show_sidebar(False)
        if name=='library':self._collapse_library_header(self._library_scroll_adjustment)
        self.sync_header_bar()

    def sync_header_bar(self):
        """Compact dashboard on the Library, presets options in presets mode, page title elsewhere."""
        if not hasattr(self,'header_title_stack'):return
        library=self.current_page()=='library'
        presets=library and getattr(self,'preset_selecting',False)
        dashboard=library and not presets and getattr(self,'_sticky_wanted',False)
        for revealer,shown in (
            (self.sticky_dashboard_revealer,dashboard),
            (self.sticky_actions_revealer,dashboard),
            (self.preset_bar_revealer,presets),
        ):
            # A crossfading revealer keeps its size while hidden; take it out
            # of the header layout once it has faded.
            if not getattr(revealer,'_forge_hides',False):
                revealer._forge_hides=True
                revealer.connect('notify::child-revealed',lambda r,*_:r.set_visible(r.get_reveal_child() or r.get_child_revealed()))
            if shown:revealer.set_visible(True)
            revealer.set_reveal_child(shown)
            if not shown and not revealer.get_child_revealed():revealer.set_visible(False)
        self.header_title_stack.set_visible_child_name('presets' if presets else 'dashboard' if library else 'page')
        # Windows ShowBrand: no sidebar brand while the full Library hero
        # shows its own logo and wordmark.
        brand=getattr(self,'sidebar_brand',None)
        if brand is not None:
            hero_visible=library and not presets and not getattr(self,'_sticky_wanted',False)
            if hero_visible:brand.add_css_class('brand-hidden')
            else:brand.remove_css_class('brand-hidden')
            brand.set_can_target(not hero_visible)
        # Windows shows page names in the page, not the title bar.
        titled=library or self.current_page() in self.PAGES_WITH_TITLES
        self.page_title.set_visible(not titled)
        # Without a centered title the Library's start and end groups size
        # independently instead of reserving symmetric space.
        self.content_header.set_show_title(not titled)

    def enter_game_mode(self,*_):
        if not self.settings.get('big_picture_ui',True):
            self.toast('Turn on Game Mode in Settings to use the controller interface.')
            return
        self.set_input_surface(True)

    # ---------------- PRESETS ----------------

    def page_column(self,content):
        """A page as one centered column, like the Library: 3% side margins, at most 1600 px."""
        scroll=Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,vexpand=True)
        clamp=Adw.Clamp(maximum_size=1600,tightening_threshold=1600)
        clamp.set_child(content)
        scroll.set_child(clamp)
        content.set_margin_top(24);content.set_margin_bottom(32)
        def resized(adjustment,*_):
            width=int(adjustment.get_page_size())
            if width<=1:return
            side=self.page_side_margin(width)
            if clamp.get_margin_start()!=side:clamp.set_margin_start(side);clamp.set_margin_end(side)
        scroll.get_hadjustment().connect('notify::page-size',resized)
        return scroll

    def build_split_presets(self):
        import nr_addons
        group=Adw.PreferencesGroup(title='Split Render Presets',
            description='Set the environment, character and DLSS 5 model for a package. Use saved presets in installation reviews.')
        if self.options.demo:
            group.add(row('Split Render presets','Available in the installed app.'))
            return group
        packages=list(nr_addons.PRESET_PACKAGES)
        selected='skynizz' if self.settings.get('runtime_provider')=='skynizz' else 'native'
        picker=safe_combo_row(title='Package',model=Gtk.StringList.new([nr_addons.PRESET_PACKAGES[key][0] for key in packages]),
                              selected=packages.index(selected))
        group.add(picker)
        body=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=8)
        group.add(body)
        def refresh(*_):
            while child:=body.get_first_child():body.remove(child)
            package=packages[picker.get_selected()]
            editor=Adw.PreferencesGroup()
            body.append(editor)
            try:catalog=nr_addons.preset_catalog(self.service.config,package)
            except Exception as error:editor.add(row('Split Render presets',str(error)));return
            if reason:=catalog.get('blocked'):
                editor.add(row('Pass roles',reason+' Open a Feeder game’s Tools to assign pass roles.'))
                return
            self.populate_split_preset_editor(editor,catalog,package,refresh)
        picker.connect('notify::selected',refresh);refresh()
        return group

    def populate_split_preset_editor(self,group,catalog,package,refresh):
        import nr_addons
        addons=catalog['addons'];models=catalog['models']
        runtime=catalog.get('runtime_nr')
        world=(runtime or {}).get('name') or 'Skynizz'
        combos=[(key,value) for key,value in catalog['combos'].items()]
        combo_row=safe_combo_row(title='Preset',subtitle='Choose a saved setup or create your own.',
                                 model=Gtk.StringList.new(['Choose manually']+[value.get('name',key) for key,value in combos]),selected=0)
        group.add(combo_row)
        slots={}
        world_choice=[{'id':nr_addons.RUNTIME,'name':world,'builds':[]}]
        for slot,optional,title,choices in (('environment',not runtime,'Environment',world_choice if runtime else addons),
                                            ('character',True,'Character detail',addons)):
            names=(['None'] if optional else [])+[a['name'] for a in choices]
            addon=safe_combo_row(title=title,model=Gtk.StringList.new(names),selected=0)
            addon.set_sensitive(optional or len(choices)>1)
            build=safe_combo_row(title=title+' build',model=Gtk.StringList.new([]),selected=0)
            group.add(addon);group.add(build)
            slots[slot]={'optional':optional,'choices':choices,'addon':addon,'build':build,'builds':[],'values':None,'values_for':None}
        if runtime:
            group.add(row('DLSS 5 model',f'The character pass shares the model installed by {world}.'))
            model_buttons={}
        else:
            model_row,model_buttons=self.nr_model_row(models,'Both passes share this model.')
            group.add(model_row)
        def chosen(slot):
            s=slots[slot];index=s['addon'].get_selected()-(1 if s['optional'] else 0)
            return s['choices'][index] if 0<=index<len(s['choices']) else None
        def position(slot,key):
            s=slots[slot];found=next((i for i,a in enumerate(s['choices']) if a['id']==key),None)
            return 0 if found is None else found+(1 if s['optional'] else 0)
        def fill_builds(slot,select=None):
            s=slots[slot];builds=(chosen(slot) or {}).get('builds',[])
            s['builds']=builds;s['build'].set_model(Gtk.StringList.new([b['label'] for b in builds]))
            pick=next((i for i,b in enumerate(builds) if (b['id']==select if select else b['default'])),0)
            if builds:s['build'].set_selected(pick)
            s['build'].set_visible(bool(builds))
        def setup():
            result={}
            model=next((key for key,button in model_buttons.items() if button.get_active()),'new')
            for slot,s in slots.items():
                addon=chosen(slot)
                if not addon:continue
                if addon['id']==nr_addons.RUNTIME:result[slot]={'addon':addon['id']};continue  # Skynizz brings its own model
                index=s['build'].get_selected()
                spec={'addon':addon['id'],'build':s['builds'][index]['id'] if index<len(s['builds']) else None,'model':model}
                if s['values'] is not None and s['values_for']==addon['id']:spec['values']=dict(s['values'])
                result[slot]=spec
            return result
        verdict=row('Compatibility','Choose the passes for this package.');group.add(verdict)
        name=Gtk.Entry(placeholder_text='Preset name',max_length=60,valign=Gtk.Align.CENTER)
        name_row=row('Preset name');name_row.add_suffix(name);group.add(name_row)
        save_row=row('Save Split Render preset','Available in reviews for compatible games.')
        save=button('Save preset',lambda *_:save_preset(),'suggested-action')
        save.set_valign(Gtk.Align.CENTER);save_row.add_suffix(save);group.add(save_row)
        state={'filling':False,'compatible':False}
        def update_save(*_):
            save.set_sensitive(state['compatible'] and bool(name.get_text().strip()))
        def check():
            result=nr_addons.preset_check(package,setup())
            state['compatible']=result['ok']
            verdict.set_subtitle('Ready to save.' if result['ok'] else result['reason']);update_save()
        def save_preset():
            if not state['compatible'] or not name.get_text().strip():return
            try:nr_addons.save_combo(self.service.config,name.get_text(),setup(),package)
            except Exception as error:verdict.set_subtitle(str(error));return
            self.toast('Split Render preset saved.');refresh()
        name.connect('changed',update_save)
        def changed(*_):
            if state['filling']:return
            combo_row.set_selected(0);check()
        for slot,s in slots.items():
            s['addon'].connect('notify::selected',lambda *_,slot=slot:(fill_builds(slot),changed()))
            s['build'].connect('notify::selected',changed)
        for model_button in model_buttons.values():
            model_button.connect('toggled',lambda widget:changed() if widget.get_active() else None)
        def combo_chosen(*_):
            index=combo_row.get_selected()
            if index<=0:return
            # The combo as it applies to this game: beside Skynizz, Skynizz is its world.
            combo=combos[index-1][1];state['filling']=True
            for slot,s in slots.items():
                spec=combo.get(slot) or {}
                s['addon'].set_selected(position(slot,spec.get('addon')))
                fill_builds(slot,spec.get('build'))
                s['values']=spec.get('values');s['values_for']=spec.get('addon')
            if model_buttons:
                model=(combo.get('environment') or {}).get('model') or (combo.get('character') or {}).get('model') or 'new'
                model_buttons.get(model,model_buttons['new']).set_active(True)
            name.set_text(combo.get('name','') if not combo.get('builtin') else '')
            state['filling']=False;check()
        combo_row.connect('notify::selected',combo_chosen)
        state['filling']=True
        for slot in slots:fill_builds(slot)
        state['filling']=False;check()

    def build_presets_page(self,tuning):
        page=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=24)
        page.add_css_class('forge-page')
        # Windows PresetsPage: a page title and one line of guidance, then the cards.
        heading=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=6)
        heading.append(label('Presets','forge-page-title'))
        heading.append(label('Your defaults for new installs. Review games to apply them to existing packages.','dim-label'))
        for child in (heading.get_first_child(),heading.get_last_child()):child.set_xalign(0)
        page.append(heading)
        if nr_addons.enabled():
            page.append(self.build_split_presets())
        group=Adw.PreferencesGroup()
        pod=Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        pod.add_css_class('presets-card')
        # Cards align with the page title (the old outer card supplied this inset).
        margins(tuning,0)
        pod.append(tuning)
        group.add(pod)
        self.presets_status=label('','dim-label')
        self.presets_status.set_margin_top(12)
        group.add(self.presets_status)
        page.append(group)

        footer=Gtk.Box(spacing=12,halign=Gtk.Align.END)
        margins(footer,16)
        self.reset_all=button('Reset',self.discard_preset_changes)
        choose=button('Select games',lambda *_:self.begin_preset_selection())
        self.apply_presets=button('Apply to all',lambda *_:self.apply_presets_to(self.configured_games(),entire=True),'suggested-action')
        footer.append(self.reset_all);footer.append(choose);footer.append(self.apply_presets)
        view=Adw.ToolbarView()
        view.set_content(self.page_column(page))
        view.add_bottom_bar(footer)
        return view

    def preset_summary_text(self,values=None):
        values=values or self.tuning_values(self.tuning_widgets)
        mfg=mfg_choice.summary(values)
        return f"NR {float(values.get('nr_strength',0)):.1f} · Sharpening {float(values.get('sharpening_strength',0)):.1f} · MFG {mfg}"

    def configured_games(self):
        return [game for game in self.games if game.get('installed') and not game.get('blocked')]

    def selected_games(self):
        return [game for game in self.games if game['game'] in self.selected_game_ids]

    def sync_presets_page(self):
        if not hasattr(self,'presets_status'):return
        count=len(self.configured_games())
        self.apply_presets.set_tooltip_text(f'Review and apply to {count} configured games')
        self.presets_status.set_text(
            'Unsaved changes · applying to all configured games saves them as your library presets.'
            if self.defaults_changed()
            else 'Saved · '+self.preset_summary_text()
        )

    def discard_preset_changes(self,*_):
        for key,widget in self.tuning_widgets.items():
            if key=='mfg_multiplier':widget.set_values(self.settings)
            else:widget.set_value(self.settings[key])
        self.strength_changed()

    def apply_presets_to(self,games,entire=False):
        """The library presets for these games, through the usual review."""
        targets=[game for game in games if game.get('installed') and not game.get('blocked')]
        if not targets:
            self.toast('Presets apply to games with features installed.')
            return
        self.launch_action('reset',entire=entire,targets=targets,visual_settings=self.tuning_values(self.tuning_widgets))

    def begin_preset_selection(self,*_):
        """Presets › Select games: the Library without the Features selector and install actions."""
        self.preset_selecting=True
        self.selected_game_ids.clear()
        self.show_page('library')
        self.refresh_library_mode()

    def end_preset_selection(self,*_):
        if not getattr(self,'preset_selecting',False):return
        self.preset_selecting=False
        self.selected_game_ids.clear()
        self.refresh_library_mode()

    def refresh_library_mode(self):
        self.select_all(False)
        if self.settings.get('library_view','posters')=='list':
            for root in list(getattr(self,'list_action_cells',{}).values()):
                if root._game is not None:self._column_bind_actions_root(root,root._game)
        self._collapse_library_header(self._library_scroll_adjustment)
        self.sync_header_bar()

    def sync_preset_bar(self):
        if not hasattr(self,'preset_summary'):return
        count=len(self.selected_game_ids)
        self.preset_summary.set_text('Applying presets · '+self.preset_summary_text())
        self.preset_apply_selected.set_label(f'Apply to Selected ({count})' if count else 'Apply to Selected')
        self.preset_apply_selected.set_sensitive(bool(count) and not self.busy)

    # ---------------- PACKAGES AND EXTRAS PAGES ----------------

    def refresh_packages_page(self):
        old=self.page_stack.get_child_by_name('packages')
        page=build_packages(self,on_selected=lambda:self.show_page('library'),column=self.page_side_margin)
        if old is not None:self.page_stack.remove(old)
        self.page_stack.add_named(page,'packages')

    def refresh_extras_page(self):
        old=self.page_stack.get_child_by_name('extras')
        column=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=24)
        # Windows ExtrasPage: page title, guidance, then each game with Diagnose NR and Tools.
        heading=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=6)
        title=label('Extras','forge-page-title');title.set_xalign(0);heading.append(title)
        intro=label('Manage standalone tools and NR diagnostics for each game.','dim-label');intro.set_xalign(0);heading.append(intro)
        column.append(heading)
        hdr=Adw.PreferencesGroup(title='RenoDX HDR')
        hdr_row=row('Game HDR','Install matching HDR mods automatically, or use a custom RenoDX package for a game.')
        hdr_row.add_prefix(Gtk.Image.new_from_icon_name('display-brightness-symbolic'))
        choose=button('Choose game',lambda *_:self.choose_hdr_game());choose.set_valign(Gtk.Align.CENTER)
        choose.set_sensitive(bool(self.games));hdr_row.add_suffix(choose);hdr.add(hdr_row);column.append(hdr)
        # Windows Prefs.Row cards: one card per game, 4px apart (libadwaita boxed-list-separate).
        group=Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        group.add_css_class('boxed-list-separate');group.add_css_class('extras-list')
        column.append(group)
        page=self.page_column(column)
        if not self.games:
            column.append(label('Your games appear here after the library scan.','dim-label'))
        for game in self.games:
            status=(game.get('profile') or 'Configured') if game.get('installed') else ('Unsupported' if game.get('blocked') else 'Not installed')
            item=row(game['name'],status)
            item.add_css_class('extras-row')
            self.add_game_art_prefix(item,game,css='extras-art')
            diagnose=button('Diagnose NR',lambda _,g=game:self.show_diagnostics(g))
            diagnose.set_valign(Gtk.Align.CENTER);diagnose.set_sensitive(bool(game.get('installed')))
            tools=button('Tools',lambda _,g=game:(self.details(g),self.detail_pages.set_visible_child_name('Tools')))
            tools.set_valign(Gtk.Align.CENTER)
            item.add_suffix(diagnose);item.add_suffix(tools)
            group.append(item)
        if old is not None:self.page_stack.remove(old)
        self.page_stack.add_named(page,'extras')

    def show_about(self,*_):
        d,b,f=self.open_panel('About rtxForge',width=420,height=280)
        b.set_spacing(8)
        b.append(label('rtxForge','title-1'))
        b.append(label('Version '+APP_VERSION,'dim-label'))
        b.append(label('new tricks for old cards','title-4'))
        b.append(label('GeForce graphics tools for Linux.','dim-label'))
        f.append(button('GitHub',lambda *_:Gio.AppInfo.launch_default_for_uri('https://github.com/lrnolivia/rtxForge',None)))
        f.append(button('Close',lambda *_:d.close()))

    def show_controller_menu(self,*_):
        if self.busy and self.task_kind!='art':return
        d,b,f=self.open_panel('Menu',width=380,height=-1)
        for title,icon,fn in [('Refresh Library','view-refresh-symbolic',self.scan),('Add Game Folder','folder-new-symbolic',self.choose_folder),('Packages','drive-multidisk-symbolic',self.show_packages),('Extras','preferences-system-symbolic',self.show_extras),('Settings','emblem-system-symbolic',self.show_settings)]:
            def invoke(*_,fn=fn):
                d.close();GLib.idle_add(lambda:(fn(),False)[1])
            b.append(icon_button(title,icon,invoke))

    def open_game_mode_preview(self, route):
        import game_mode_launcher
        try:
            child=game_mode_launcher.activate(ROOT,preview=route)
        except (OSError, ValueError, RuntimeError) as error:
            self.toast(str(error))
            return
        def wait():
            if code:=child.wait():
                GLib.idle_add(self.toast,f'Game Mode preview stopped with exit {code}.')
        threading.Thread(target=wait,daemon=True,name='game-mode-preview').start()

    def _open_native_game_mode(self,wait_for_idle=False):
        if not getattr(self,'_native_game_mode_requested',False):
            self._native_game_mode_pending=False
            return False
        def restore(code=None, error=None):
            self._native_game_mode_pending=False
            self._native_game_mode=None
            self.settings.update(library_media.load_settings(self.service.config))
            self.present()
            self.apply_display_preferences()
            self.scan()
            if error:self.toast('Game Mode could not open: '+str(error))
            elif code:self.toast('Game Mode closed unexpectedly. Your Desktop session is still available.')
            return False
        try:
            if self.busy:
                if wait_for_idle:
                    GLib.timeout_add(250,self._open_native_game_mode,True)
                    return False
                self._native_game_mode_pending=False
                self.toast('Finish the current operation before switching interfaces.')
                return False
            import game_mode_launcher
            child=game_mode_launcher.start(ROOT,appearance=getattr(self,'_native_game_mode_appearance',False))
            self._native_game_mode_appearance=False
            self._native_game_mode=child
            self.set_visible(False)
            def wait():
                code=child.wait()
                GLib.idle_add(restore,code,None)
            threading.Thread(target=wait,daemon=True,name='game-mode-handoff').start()
        except (OSError,ValueError,KeyError) as error:restore(None,error)
        return False

    def set_input_surface(self,couch,wait_for_idle=False):
        if not hasattr(self,'input_stack'):return
        self._native_game_mode_requested=bool(couch)
        if couch and self.settings.get('big_picture_ui',True):
            if self.options.demo:
                self.toast('Open the native Game Mode preview to review its controller interface.')
                return
            if not getattr(self,'_native_game_mode_pending',False):
                self._native_game_mode_pending=True
                GLib.idle_add(self._open_native_game_mode,wait_for_idle)
            return
        self.input_stack.set_visible_child_name('desktop')
        self.apply_display_preferences()
        self.controller_hud.set_visible(False)

    def set_input_kind(self,kind):
        if getattr(self,'input_kind',None)==kind:return
        self.input_kind=kind

    def keyboard_input(self,_controller=None,keyval=None,_keycode=None,state=0):
        self.set_input_kind('keyboard')
        if keyval==Gdk.KEY_Left and state&Gdk.ModifierType.ALT_MASK:return self.navigate_back()
        return False

    def poll_controller(self):
        actions=self.controller.poll()
        if getattr(self,'_native_game_mode_pending',False):return True
        self.apply_display_preferences()
        panel=self.dialog if isinstance(self.dialog,ResizablePanelWindow) and self.dialog.get_mapped() else None
        active_panel=panel if panel and panel.is_active() else None
        if not self.is_active() and not active_panel:return True
        scroll=self.controller.scroll if not active_panel and not self.get_visible_dialog() else 0
        if actions or scroll:
            self.last_controller_input=time.monotonic();self._pointer_origin=None
            self.set_input_kind('controller')
        for action in actions:
            dialog=active_panel or self.get_visible_dialog()
            if not dialog:
                if not self.settings.get('big_picture_ui',True):
                    direction={'up':Gtk.DirectionType.UP,'down':Gtk.DirectionType.DOWN,'left':Gtk.DirectionType.LEFT,'right':Gtk.DirectionType.RIGHT,'previous':Gtk.DirectionType.TAB_BACKWARD,'next':Gtk.DirectionType.TAB_FORWARD}.get(action)
                    if direction is not None:self.child_focus(direction)
                    elif action=='accept' and self.get_focus():self.get_focus().activate()
                    continue
                self.set_input_surface(True)
                continue
            if action in ('up','down','left','right','previous','next'):
                direction={'up':Gtk.DirectionType.UP,'down':Gtk.DirectionType.DOWN,'left':Gtk.DirectionType.LEFT,'right':Gtk.DirectionType.RIGHT,'previous':Gtk.DirectionType.TAB_BACKWARD,'next':Gtk.DirectionType.TAB_FORWARD}[action]
                dialog.child_focus(direction)
            elif action=='accept':
                focus=dialog.get_focus()
                while focus and focus is not dialog:
                    if focus.activate():break
                    focus=focus.get_parent()
            elif action=='back' and dialog.get_can_close():dialog.close()
        return True

    def make_action_button(self,text,callback):return button(text,callback)
    def poster_art_path(self,game):return poster_art_path(game)
    def capsule_art_path(self,game):return capsule_art_path(game)
    def wide_art_path(self,game):return capsule_art_path(game) or str(LIBRARY_GHOST_TEXTURE)
    def make_art_picture(self,width,height):return FixedArtworkPicture(width,height)

    def support_reason(self,game):
        reason=str(game.get('blocked',''))
        if reason=='Anti-cheat detected' and self.adoptable(game):return overview_facts.OFFLINE_ADOPTION_NOTE
        return {'No Windows executable found':'This game does not have a Windows launch file that rtxForge can use.',
                'Anti-cheat detected':'This game uses anti-cheat software. rtxForge does not install graphics tools into anti-cheat protected games.',
                'No native DLSS-G detected':'This game does not include the native NVIDIA frame-generation files required by the tools rtxForge currently supports.'}.get(reason,user_messages.friendly_error(reason))

    def decorate_support_artwork(self,artwork,picture,game,path):
        unsupported=bool(game.get('blocked')) and not self.adoptable(game)
        picture.set_opacity(0.45 if unsupported else 1.0)
        picture.support_desaturated=unsupported
        if unsupported and path and Path(path).is_file():
            cache=getattr(self,'_muted_art_cache',{})
            key=(path,Path(path).stat().st_mtime_ns)
            if key not in cache:
                try:
                    pix=GdkPixbuf.Pixbuf.new_from_file_at_scale(path,1400,1400,True)
                    muted=pix.copy();pix.saturate_and_pixelate(muted,0.1,False)
                    cache[key]=Gdk.Texture.new_for_pixbuf(muted)
                except (GLib.Error,OSError):cache[key]=None
                self._muted_art_cache=cache
            if cache[key]:picture.set_paintable(cache[key])
        info=getattr(artwork,'support_info',None)
        if info is None:
            info=Gtk.Button(child=caution_image(14),halign=Gtk.Align.START,valign=Gtk.Align.START)
            info.add_css_class('support-info');info.set_margin_top(10);info.set_margin_start(10)
            info.connect('clicked',lambda *_:self.show_support_help(info))
            artwork.add_overlay(info);artwork.set_measure_overlay(info,False)
            artwork.support_info=info
        info._support_game=game
        info.set_visible(unsupported)
        if unsupported:
            reason=self.support_reason(game)
            info.set_tooltip_text('Not supported · '+reason)
            info.update_property([Gtk.AccessibleProperty.LABEL,Gtk.AccessibleProperty.DESCRIPTION],['Why this game is not supported',reason])

    def unsupported_notice(self,game):
        listing=Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        listing.add_css_class('boxed-list');listing.add_css_class('unsupported-notice')
        content=Gtk.Box(spacing=12)
        margins(content,16)
        icon=caution_image(24);icon.set_valign(Gtk.Align.START)
        icon.set_margin_top(2);icon.add_css_class('unsupported-caution')
        content.append(icon)
        explanation=label(self.support_reason(game))
        explanation.set_wrap(True);explanation.set_xalign(0)
        explanation.set_hexpand(True);explanation.set_valign(Gtk.Align.START)
        content.append(explanation)
        listing.append(content)
        return listing

    def show_support_help(self,control):
        popover=getattr(control,'support_popover',None)
        if popover is None:
            popover=Gtk.Popover(autohide=True)
            popover.set_parent(control);control.support_popover=popover
        notice=self.unsupported_notice(control._support_game)
        notice.set_size_request(320,-1)
        popover.set_child(notice);popover.popup()

    def review_check_view(self,dialog,body,games):
        body.add_css_class('review-check-body');body.set_spacing(10)
        body.append(label('Preparing your review','title-2'))
        body.append(label('Checking compatibility and the changes each game needs.','dim-label'))
        card=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=8)
        card.add_css_class('card');margins(card,2)
        line=Gtk.Box(spacing=12);margins(line,12)
        line.set_margin_bottom(4)
        art=ListArtwork();art.add_css_class('review-bezel');art.set_margin_top(0);art.set_margin_bottom(0);line.append(art)
        card.add_css_class('review-game')
        text=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=4,hexpand=True,valign=Gtk.Align.CENTER)
        current=label('Getting files ready','heading');stage=label('Checking the feature package','dim-label')
        text.append(current);text.append(stage);line.append(text)
        spinner=Gtk.Spinner(spinning=True,width_request=24,height_request=24);line.append(spinner)
        card.append(line)
        counter=label(f'0 of {len(games)} checked','dim-label');counter.set_margin_start(16);counter.set_margin_end(16)
        card.append(counter)
        bar=Gtk.ProgressBar();bar.set_margin_start(16);bar.set_margin_end(16);bar.set_margin_bottom(16)
        card.append(bar);body.append(card)
        body.append(label('Your files will only change after you review and confirm.','dim-label'))
        state={'dialog':dialog,'art':art,'game':current,'stage':stage,'counter':counter,'bar':bar,'total':len(games),'determinate':False,'sequence':0,'card':card,'accent':None}
        self.review_check_state=state
        scroll=body.get_parent()
        while scroll and not isinstance(scroll,Gtk.ScrolledWindow):scroll=scroll.get_parent()
        if scroll:
            scroll.set_policy(Gtk.PolicyType.NEVER,Gtk.PolicyType.NEVER)
            scroll.set_vexpand(False)
            scroll.get_vadjustment().set_value(0)
            def fit():
                if self.review_check_state is not state:return False
                width=max(320,dialog.get_content_width()-48)
                natural=body.measure(Gtk.Orientation.VERTICAL,width)[1]
                scroll.set_max_content_height(-1);scroll.set_min_content_height(natural)
                scroll.set_propagate_natural_height(True)
                shell=dialog.get_child();chrome=0;child=shell.get_first_child()
                while child:
                    if child is not scroll:chrome+=child.measure(Gtk.Orientation.VERTICAL,width)[1]
                    child=child.get_next_sibling()
                dialog.set_content_height(natural+chrome)
                return False
            GLib.timeout_add(50,fit)
        def pulse():
            if getattr(self,'review_check_state',None) is not state or self.dialog is not dialog:return False
            if not state['determinate']:bar.pulse()
            return True
        GLib.timeout_add(100,pulse)

    def review_check_event(self,event,state):
        state['stage'].set_text(user_messages.friendly_status(event['label']))
        if event.get('phase')!='review-check':return
        state['determinate']=True
        checked=event['checked'];total=event['total']
        state['counter'].set_text(f'{checked} of {total} checked')
        game=next((g for g in self.operation_games if g['name']==event.get('game')),None)
        if game:
            state['game'].set_text(game['name']);state['art'].set_artwork(capsule_art_path(game))
            if state['accent']:state['card'].remove_css_class(state['accent'])
            state['accent']=self._ensure_game_accent(game)
            if state['accent']:state['card'].add_css_class(state['accent'])
        state['sequence']+=1;sequence=state['sequence']
        start=state['bar'].get_fraction();target=checked/max(1,total);began=time.monotonic()
        settings=Gtk.Settings.get_default()
        if not settings or not settings.get_property('gtk-enable-animations'):
            state['bar'].set_fraction(target);return
        def animate():
            if getattr(self,'review_check_state',None) is not state or state['sequence']!=sequence:return False
            t=min(1,(time.monotonic()-began)/0.18)
            state['bar'].set_fraction(start+(target-start)*(1-(1-t)**3))
            return t<1
        self.add_tick_callback(lambda _widget,_clock:animate())

    def populate_tools(self,body,game):
        import renodx_hdr
        tools=Adw.PreferencesGroup(title='Tools')
        diagnose=row('Diagnose NR','Read saved NR settings, runtime hashes and log evidence.')
        action=button('Diagnose',lambda *_:self.show_diagnostics(game));action.set_valign(Gtk.Align.CENTER);diagnose.add_suffix(action);tools.add(diagnose);body.append(tools)
        hdr=Adw.PreferencesGroup(title='ReShade &amp; add-ons',description='Manage ReShade, RenoDX, shaders and presets for this game.')
        runtime=row('ReShade runtime','Install the official runtime or import your own package, shaders or preset.')
        runtime_actions=Gtk.Box(spacing=8,valign=Gtk.Align.CENTER)
        for kind,title in [('reshade','Install ReShade'),('reshade-import','Import package…')]:
            control=button(title,lambda _,kind=kind:self.choose_extra(game,kind));control.set_sensitive(not self.options.demo);runtime_actions.append(control)
        runtime.add_suffix(runtime_actions);hdr.add(runtime)
        hdr_row=row('RenoDX','Checking the matching game add-on and required ReShade files…')
        hdr_actions=Gtk.Box(spacing=8,valign=Gtk.Align.CENTER)
        install=button('Install RenoDX',lambda *_:self.review_hdr(game))
        remove=button('Remove RenoDX',lambda *_:self.review_hdr(game,remove=True))
        install.set_sensitive(False);remove.set_visible(False)
        hdr_actions.append(install);hdr_actions.append(remove)
        choose=button('Use custom add-on…',lambda *_:self.choose_custom_hdr(game));choose.set_sensitive(not self.options.demo);hdr_actions.append(choose)
        hdr_row.add_suffix(hdr_actions);hdr.add(hdr_row);body.append(hdr)
        def show_hdr(result):
            hdr_row.set_subtitle(result['message']+'\n'+result.get('notes',''))
            installed=result.get('installed',False)
            install.set_label('Update RenoDX' if installed else 'Install RenoDX')
            install.set_sensitive(result.get('available',False) and (not installed or result.get('update',False)))
            install.set_visible(not installed or result.get('update',False));remove.set_visible(installed)
        if self.options.demo:hdr_row.set_subtitle('The matching RenoDX add-on is checked in the installed app.')
        else:
            def load_hdr():
                result=renodx_hdr.status(self.service.config,game)
                GLib.idle_add(show_hdr,result)
            threading.Thread(target=load_hdr,daemon=True).start()
        other=row('Other add-ons','Choose a ReShade .addon64 file.')
        addon=button('Choose add-on…',lambda *_:self.choose_extra(game,'addon'));addon.set_sensitive(not self.options.demo);addon.set_valign(Gtk.Align.CENTER);other.add_suffix(addon);hdr.add(other)
        downloads=row('ReShade downloads','Open the official ReShade website.')
        open_downloads=button('Open website',lambda *_:Gio.AppInfo.launch_default_for_uri('https://reshade.me/',None));open_downloads.set_valign(Gtk.Align.CENTER);downloads.add_suffix(open_downloads);hdr.add(downloads)
        self.populate_nr_addons(body,game)
        if not self.options.demo:
            import extra_tools
            recovery=Adw.PreferencesGroup(title='Previous changes')
            for record in extra_tools.recoveries(self.service.config,game):
                item=row(extra_tools.KINDS[record['kind']],record['date'])
                item.add_suffix(button('Restore',lambda _,r=record:self.review_extra_restore(r)))
                recovery.add(item)
            body.append(recovery)

    def review_list(self):
        listing=Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        listing.add_css_class('boxed-list');listing.add_css_class('review-list')
        GLib.timeout_add(80,self.size_review_panel,listing)
        return listing

    def size_review_panel(self,listing):
        # Measure the finished panel, keeping at most five complete rows visible.
        scroll=listing.get_parent()
        while scroll and not isinstance(scroll,Gtk.ScrolledWindow):scroll=scroll.get_parent()
        if scroll is None:return False
        body=scroll.get_child()
        if isinstance(body,Gtk.Viewport):body=body.get_child()
        dialog=self.dialog
        if dialog is None or not hasattr(dialog,'set_content_height'):return False
        shell=scroll.get_parent()
        if shell is not dialog.get_child():return False
        footer=shell.get_last_child()
        footer.set_margin_top(28)
        footer.remove_css_class('progress-footer')
        width=max(320,body.get_width() or dialog.get_content_width()-48)
        natural=body.measure(Gtk.Orientation.VERTICAL,width)[1]
        rows=[]
        def collect(widget):
            if widget.has_css_class('review-list'):
                entry=widget.get_first_child()
                while entry:
                    rows.append(entry);entry=entry.get_next_sibling()
                return
            child=widget.get_first_child()
            while child:collect(child);child=child.get_next_sibling()
        collect(body)
        heights=[row.measure(Gtk.Orientation.VERTICAL,width)[1] for row in rows]
        visible=natural
        if len(rows)>5:
            ok,bounds=rows[4].compute_bounds(scroll)
            visible=round(bounds.get_y()+bounds.get_height()+scroll.get_vadjustment().get_value()) if ok else natural-sum(heights[5:])
        chrome=0;child=shell.get_first_child()
        while child:
            if child is not scroll:chrome+=child.measure(Gtk.Orientation.VERTICAL,width)[1]
            child=child.get_next_sibling()
        available=max(320,self.get_height()-48-chrome)
        if visible>available:
            boundaries=[]
            for row in rows[:5]:
                ok,bounds=row.compute_bounds(scroll)
                if ok:
                    end=round(bounds.get_y()+bounds.get_height()+scroll.get_vadjustment().get_value())
                    if end<=available:boundaries.append(end)
            visible=max(boundaries) if boundaries else available
        scroll.set_max_content_height(-1)
        scroll.set_min_content_height(visible)
        scroll.set_max_content_height(visible)
        scroll.set_propagate_natural_height(True)
        dialog.set_content_height(visible+chrome)
        return False

    def review_entry(self,title,subtitle='',game=None,badge=None,details=None,icon='text-x-generic-symbolic'):
        entry=Adw.ActionRow(title=str(title),subtitle=str(subtitle))
        entry.set_use_markup(False);entry.set_subtitle_lines(0)
        entry.add_css_class('review-game')
        if game:
            accent=self._ensure_game_accent(game)
            if accent:entry.add_css_class(accent)
        path=capsule_art_path(game) if game else None
        if game:
            # Reuse the actual Library artwork and its approved ghost layer.
            bezel=ListArtwork();bezel.set_artwork(path)
            bezel.picture.set_content_fit(Gtk.ContentFit.CONTAIN)
            bezel.button.set_can_target(False);bezel.button.set_focusable(False)
        else:
            # Not a game: a square icon tile, not an empty capsule-sized frame.
            bezel=Gtk.Frame(width_request=49,height_request=49,valign=Gtk.Align.CENTER)
            bezel.set_child(Gtk.Image(icon_name=icon,pixel_size=24,halign=Gtk.Align.CENTER,valign=Gtk.Align.CENTER))
        bezel.add_css_class('review-bezel');bezel.set_overflow(Gtk.Overflow.HIDDEN)
        entry.add_prefix(bezel)
        if badge:
            pill=label(badge,'review-badge');pill.set_valign(Gtk.Align.CENTER);entry.add_suffix(pill)
        if details is not None:
            entry.add_suffix(self.details_button(details))
        return entry

    def review_game(self,name,game_id=None):
        return next((g for g in self.games if (game_id and g['game']==game_id) or g['name']==name),None)

    def add_game_art_prefix(self,entry,game,css=None):
        art=ListArtwork()
        art.set_artwork(capsule_art_path(game) if game else None)
        art.picture.set_content_fit(Gtk.ContentFit.COVER if css else Gtk.ContentFit.CONTAIN)
        if css:art.add_css_class(css);art.set_overflow(Gtk.Overflow.HIDDEN)
        art.button.set_can_target(False)
        art.button.set_focusable(False)
        art.set_valign(Gtk.Align.CENTER)
        if game:
            accent=self._ensure_game_accent(game)
            if accent:entry.add_css_class(accent)
        entry.add_prefix(art)

    make_brand_icon=staticmethod(make_brand_icon)

    def artwork_preferences(self,game):
        """Role-specific local artwork with explicit, reversible selection."""
        group=Adw.PreferencesGroup(
            title='Custom Artwork',
            description='Artwork changes also sync to your local Steam library. Reset restores your original Steam artwork.',
        )
        artwork_body=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=16)
        group.add(artwork_body)
        artwork_body.append(button('Sync artwork to Steam',lambda *_:self.sync_steam_artwork(game=game)))
        group.artwork_controls={}
        accent_path=accent_source(game)
        try:
            editor_accent=artwork_accent(accent_path,self.settings.get('game_accents',{}).get(game['game'])) if accent_path else None
        except Exception:editor_accent=None
        cards=Gtk.Box(spacing=16,homogeneous=True)
        artwork_body.append(cards)
        for role,title,hint,width,height in (
            ('poster','Poster','600 × 900',72,108),
            ('capsule','Wide Capsule','920 × 430',132,62),
            ('hero','Hero','1920 × 620',156,50),
        ):
            path=poster_art_path(game) if role=='poster' else capsule_art_path(game) if role=='capsule' else game.get('hero')
            item=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=12,hexpand=True)
            item.add_css_class('artwork-editor')
            if editor_accent:item.add_css_class(editor_accent)
            heading=label(title,'heading');heading.set_halign(Gtk.Align.CENTER)
            item.append(heading)
            canvas=Gtk.CenterBox(height_request=120)
            frame=Gtk.Frame(valign=Gtk.Align.CENTER,halign=Gtk.Align.CENTER)
            frame.add_css_class('artwork-preview')
            frame.set_overflow(Gtk.Overflow.HIDDEN)
            preview=FixedArtworkPicture(width,height)
            if path and Path(path).is_file():
                try:preview.set_paintable(Gdk.Texture.new_from_filename(str(path)))
                except Exception:pass
            if preview.get_paintable() is None:
                placeholder=Gtk.CenterBox(width_request=width,height_request=height)
                placeholder.set_center_widget(Gtk.Image(icon_name='applications-games-symbolic',pixel_size=24))
                frame.set_child(placeholder)
            else:frame.set_child(preview)
            canvas.set_center_widget(frame)
            item.append(canvas)
            dimensions=label(hint,'dim-label');dimensions.set_halign(Gtk.Align.CENTER)
            item.append(dimensions)
            actions=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=8)
            controls={}
            for key,text,icon in (
                ('choose','Choose Image','image-x-generic-symbolic'),
                ('search','Browse artwork','system-search-symbolic'),
                ('reset','Reset','edit-undo-symbolic'),
            ):
                callbacks={'choose':self.choose_game_artwork,'search':self.search_game_artwork,'reset':self.reset_game_artwork}
                control=icon_button(text,icon,lambda *_,r=role,fn=callbacks[key]:fn(game,r))
                control.set_sensitive(not self.options.demo)
                control.set_tooltip_text('Preview mode' if self.options.demo else text)
                actions.append(control);controls[key]=control
            item.append(actions)
            cards.append(item)
            group.artwork_controls[role]={'row':item,'preview':preview,'canvas':canvas,**controls}
        return group

    def steam_shortcut_added(self):
        if self.options.demo:return False
        import steam_self_install
        try:return steam_self_install.shortcut_status(self.service.config,self.settings)['added']
        except Exception:return False

    def toggle_rtxforge_in_steam(self,*_):
        self.add_rtxforge_to_steam()

    def refresh_steam_shortcut_action(self):
        added=self.steam_shortcut_added()
        if getattr(self,'steam_shortcut_row',None):
            self.steam_shortcut_row.set_title('rtxForge is in Steam' if added else 'Add rtxForge to Steam')
            self.steam_shortcut_button.set_label('Update Steam Shortcut' if added else 'Add to Steam')
            (self.steam_shortcut_button.remove_css_class if added else self.steam_shortcut_button.add_css_class)('suggested-action')

    def add_rtxforge_to_steam(self,*_):
        if self.options.demo:self.toast('Steam integration is disabled in preview mode.');return
        import steam_self_install,copy
        settings=copy.deepcopy(self.settings)
        self.start('Checking rtxForge in Steam',lambda:steam_self_install.review(self.service.config,settings),
                   lambda review:self.review_rtxforge_steam(review,settings))

    def review_rtxforge_steam(self,review,settings):
        import steam_self_install
        titles={'poster':'Poster','capsule':'Wide capsule','hero':'Hero background','logo':'Transparent logo'}
        messages={'add':'Add the bundled artwork.','replace':'Replace existing custom artwork. Your current image will be backed up.','unchanged':'The bundled artwork is already in place.'}
        badges={'add':'New','replace':'Replace','unchanged':'Unchanged'}
        art={'game':'rtxforge:self','name':'rtxForge','capsule':str(ROOT/'packaging/steam-artwork/exports/rtxforge-steam-wide.png')}
        rows=[{'name':titles[slot['role']],'detail':messages[slot['status']],'badge':badges[slot['status']],'art':art} for slot in review['roles']]
        def run(_review):
            return steam_self_install.install(self.service.config,settings,reviewed=review)
        def done(result):
            self.refresh_steam_shortcut_action()
            if result['errors']:raise RuntimeError('The Steam shortcut is available, but some artwork still needs syncing: '+'; '.join(result['errors']))
            if result.get('preserved'):return 'rtxForge is in Steam. Your existing custom artwork was kept.'
            return 'rtxForge and its artwork are ready in Steam. Restart Steam to refresh its library.'
        profile=Gtk.Button(label='Choose Steam Profile',halign=Gtk.Align.START)
        profile.connect('clicked',lambda *_:(self.dialog.force_close() if self.dialog else None,self.choose_steam_artwork_profile()))
        flow=self.review_write('steam-shortcut',{'operation':'steam-shortcut','rows':rows,'blocked':[]},run=run,
            details=['Add rtxForge to Steam' if review['created'] else 'Update Steam Shortcut','Steam account '+review['profile']],
            note='This app’s shortcut will open the current Game Mode. Its bundled artwork will also be updated. Replaced images are backed up. Restart Steam afterward to refresh its library.',
            done=done,extra=profile)
        if flow is not None:flow.primary.set_label('Add & Apply Artwork' if review['created'] else 'Apply Artwork')

    def show_game_artwork(self,game):
        d,b,f=self.open_panel('Artwork · '+game.get('name','Game'),width=800,height=600)
        b.append(self.artwork_preferences(game))

    def choose_steam_artwork_profile(self,*_):
        import steam_artwork
        try:accounts=steam_artwork.profiles(self.service.config)
        except Exception as error:self.error(str(error));return
        d,b,f=self.open_panel('Steam artwork profile',width=580,height=420)
        b.append(label('Choose the local Steam account whose artwork rtxForge should update.','dim-label'))
        if not accounts:b.append(label('No Steam profile found. Open Steam once, then try again.'))
        for account in accounts:
            def choose(*_,account=account):
                self.settings['steam_artwork_profile']={'root':account['root'],'userid':account['userid']}
                library_media.save_settings(self.service.config,self.settings)
                d.close();self.toast('Steam artwork profile selected')
            b.append(button('Steam account '+account['userid']+' · '+account['root'],choose))

    def sync_steam_artwork(self,*_,game=None,refresh=False):
        import steam_artwork,copy
        if self.options.demo:self.toast('Steam artwork sync is disabled in preview mode.');return
        if self.busy and self.task_kind!='art':return
        settings=copy.deepcopy(self.settings)
        if game and refresh:
            import artwork_overrides
            game.update(artwork_overrides.apply(settings,game,game))
        targets=[game] if game else [g for g in self.games if settings.get('game_artwork',{}).get(g['game']) or settings.get('steam_artwork_pending',{}).get(g['game']) or any(g.get(role) for role in steam_artwork.SUFFIX)]
        if not targets:self.toast('No custom artwork to sync yet.');return
        def work():
            result={'images':0,'success':[],'errors':[]}
            for item in targets:
                try:
                    pending=settings.get('steam_artwork_pending',{}).get(item['game'],{})
                    changes=steam_artwork.sync_game(self.service.config,settings,item,reset_roles=[role for role,value in pending.items() if value=='reset'],include_displayed=not refresh)
                    result['images']+=sum(bool(change.get('changed')) for change in changes)
                    result['success'].append(item['game'])
                except Exception as error:result['errors'].append(item.get('name','Game')+': '+str(error))
            return result
        def ready(result):
            for key in result['success']:self.settings.setdefault('steam_artwork_pending',{}).pop(key,None)
            library_media.save_settings(self.service.config,self.settings)
            if result['errors']:
                d,b,f=self.open_panel('Artwork saved locally',width=650,height=460)
                b.append(label(str(result['images'])+' Steam images updated. Some artwork still needs syncing.','dim-label'))
                for error in result['errors']:b.append(label(error,'dim-label'))
                f.append(button('Choose Steam profile',lambda *_:(d.close(),self.choose_steam_artwork_profile())))
            else:self.toast('Artwork synced to Steam. Restart Steam if its cached images have not refreshed.')
            if refresh and not result['errors']:self.refresh_game_artwork(game)
            elif refresh:
                self.show_games(self.games,art=False)
        if game is None:
            # Library-wide sync is reviewed first, like every other write.
            def reviewed_done(result):
                for key in result['success']:self.settings.setdefault('steam_artwork_pending',{}).pop(key,None)
                library_media.save_settings(self.service.config,self.settings)
                if result['errors']:raise RuntimeError(str(result['images'])+' Steam images updated. Some artwork still needs syncing: '+'; '.join(result['errors']))
                return str(result['images'])+' Steam images updated. Restart Steam if its cached images have not refreshed.'
            review={'operation':'artwork','rows':[{'name':item['name'],'game':item['game'],'detail':'Send your chosen artwork to Steam'} for item in targets],'blocked':[]}
            self.review_write('artwork',review,run=lambda _review:work(),details=['Sync','Replaced Steam images are backed up'],done=reviewed_done)
            return
        self.start('Syncing artwork to Steam',work,ready)

    def refresh_game_artwork(self,game):
        def ready(result):
            game.update(result)
            self._ensure_game_accent(game)
            self.show_games(self.games,art=False)
            self.details(game)
        self.start('Updating artwork',lambda:library_media.LibraryMedia(self.service.config,self.settings).enrich(game),ready)

    def choose_game_artwork(self,game,role):
        import artwork_overrides
        if getattr(self,'_artwork_file_chooser',None) is not None:return
        # Desktop Game Details is a separate movable window, not the library.
        panel=getattr(self,'dialog',None)
        parent=panel if isinstance(panel,Gtk.Window) and panel.get_visible() else self
        chooser=Gtk.FileDialog(title='Choose '+role+' artwork')
        chooser.set_modal(True)
        self._artwork_file_chooser=chooser
        formats=Gtk.FileFilter();formats.set_name('Images (PNG, JPEG, WebP)')
        for mime in ('image/png','image/jpeg','image/webp'):formats.add_mime_type(mime)
        filters=Gio.ListStore.new(Gtk.FileFilter);filters.append(formats);chooser.set_filters(filters)
        def chosen(dialog,result):
            if getattr(self,'_artwork_file_chooser',None) is dialog:
                self._artwork_file_chooser=None
            try:path=dialog.open_finish(result).get_path()
            except GLib.Error:
                if parent.get_visible():parent.present()
                return
            if not path:return
            try:
                with open(path,'rb') as stream:data=stream.read(artwork_overrides.MAX_BYTES+1)
                artwork_overrides.store(self.service.config,self.settings,game,role,data)
            except Exception as error:self.error(str(error));return
            self.sync_steam_artwork(game=game,refresh=True)
        try:chooser.open(parent,None,chosen)
        except Exception as error:
            self._artwork_file_chooser=None
            self.error(str(error))

    def reset_game_artwork(self,game,role):
        import artwork_overrides
        try:artwork_overrides.reset(self.service.config,self.settings,game,role)
        except Exception as error:self.error(str(error));return
        game.pop(role,None)
        self.sync_steam_artwork(game=game,refresh=True)

    def show_steamgrid_connection(self,*_,on_connected=None):
        import steamgrid_client,steamgrid_credentials
        dialog,body,footer=self.open_panel('Connect SteamGridDB',width=560,height=430)
        body.append(label('Choose artwork from SteamGridDB in Desktop or Game Mode. Connect once with your own API key.','dim-label'))
        body.append(button('Get my key',lambda *_:Gio.AppInfo.launch_default_for_uri('https://www.steamgriddb.com/profile/preferences/api',None)))
        entry=Gtk.PasswordEntry(show_peek_icon=True,hexpand=True)
        entry.set_property('placeholder-text','Paste your SteamGridDB API key')
        entry.update_property([Gtk.AccessibleProperty.LABEL],['SteamGridDB API key'])
        entry.set_tooltip_text('Stored only in your system password wallet')
        body.append(entry)
        status=label('Checking your saved connection…','dim-label');status.set_wrap(True);body.append(status)
        body.append(label('Your key is saved in the system password wallet, never in app settings or your game files.','dim-label'))
        state={'closed':False,'busy':False,'saved':False,'generation':0,'token':None}
        connect=button('Connect',lambda *_:connect_key(),'suggested-action')
        disconnect=button('Disconnect',lambda *_:disconnect_key())
        footer.append(disconnect);footer.append(connect)
        def controls():
            connect.set_sensitive(not state['busy'] and not self.options.demo)
            disconnect.set_sensitive(not state['busy'] and state['saved'] and not self.options.demo)
            entry.set_sensitive(not state['busy'])
        def close(*_):
            state['closed']=True;state['generation']+=1;entry.set_text('')
            if state['token']:state['token'].cancel()
        dialog.connect('closed',close)
        def run(work,ready):
            if state['busy']:return
            state['busy']=True;state['generation']+=1
            generation=state['generation'];token=Gio.Cancellable();state['token']=token;controls()
            def finish(value,error):
                if state['closed'] or generation!=state['generation']:return False
                state['busy']=False;state['token']=None
                if error:status.set_text(error)
                else:ready(value)
                controls();return False
            def worker():
                try:value=work(token);error=None
                except (steamgrid_credentials.CredentialError,ValueError) as problem:
                    value=None;error=str(problem)
                except Exception:
                    value=None;error='Could not connect. Check your internet connection and system password wallet, then try again.'
                GLib.idle_add(finish,value,error)
            threading.Thread(target=worker,daemon=True).start()
        def connect_key():
            try:key=steamgrid_credentials.normalize_key(entry.get_text())
            except ValueError as error:status.set_text(str(error));return
            status.set_text('Checking key and saving securely…')
            def work(token):
                client=steamgrid_client.Client(key);client.validate()
                if token.is_cancelled():raise steamgrid_credentials.CredentialError('Connection cancelled.')
                steamgrid_credentials.save_key(key,cancel=token)
                return client
            def ready(client):
                entry.set_text('');state['saved']=True
                status.set_text('Connected. Desktop and Game Mode share this connection.')
                connect.set_label('Replace key')
                if on_connected:
                    dialog.close();on_connected(client)
            run(work,ready)
        def disconnect_key():
            status.set_text('Removing saved connection…')
            def ready(external):
                state['saved']=False;entry.set_text('');connect.set_label('Connect')
                status.set_text('Saved key removed. An external environment key is still configured.' if external else 'Disconnected. Your downloaded artwork stays in place.')
            run(lambda token:steamgrid_credentials.clear_key(cancel=token),ready)
        def loaded(key):
            state['saved']=bool(key);connect.set_label('Replace key' if key else 'Connect')
            status.set_text('Connected. Desktop and Game Mode share this connection.' if key else 'Get your key, paste it above, then choose Connect.')
            if not key:entry.grab_focus()
        self._steamgrid_connection_review={'dialog':dialog,'entry':entry,'status':status,'connect':connect,'disconnect':disconnect,'state':state}
        if self.options.demo:
            status.set_text('Preview only. No credentials are read or saved.');controls()
        else:run(lambda token:steamgrid_credentials.load_key(cancel=token),loaded)

    def search_game_artwork(self,game,role):
        import steamgrid_client
        if self.options.demo:
            self.open_steamgrid_search(game,role)
            return
        if getattr(self,'_steamgrid_loading',False):return
        self._steamgrid_loading=True
        def ready(client):
            self._steamgrid_loading=False
            if client:self.open_steamgrid_search(game,role,client=client)
            else:self.show_steamgrid_connection(on_connected=lambda client:self.open_steamgrid_search(game,role,client=client))
            return False
        def work():
            try:client=steamgrid_client.Client()
            except Exception:client=None
            GLib.idle_add(ready,client)
        threading.Thread(target=work,daemon=True).start()

    def open_steamgrid_search(self,game,role,client=None):
        import steamgrid_client,artwork_overrides
        from concurrent.futures import ThreadPoolExecutor
        client=client or steamgrid_client.Client()
        title={'poster':'Posters','capsule':'Wide capsules','hero':'Heroes','logo':'Logos'}[role]
        dialog,body,footer=self.open_panel(title+' for '+game['name'],width=800,height=700)
        state={'generation':0,'match':None,'page':0,'assets':[],'picked':None,'closed':False,'loading':False}
        pool=ThreadPoolExecutor(max_workers=4,thread_name_prefix='artwork-preview')
        def close(*_):
            state['closed']=True;state['generation']+=1;pool.shutdown(wait=False,cancel_futures=True)
        dialog.connect('closed',close)
        def current(token):return not state['closed'] and self.dialog is dialog and state['generation']==token
        status=label('Community artwork from SteamGridDB · static images','dim-label');status.set_wrap(True)
        stack=Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE,vexpand=True)
        browse=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=12)
        searchline=Gtk.Box(spacing=8)
        query=Gtk.SearchEntry(placeholder_text='Search for a different game',hexpand=True);query.set_text(game['name'])
        searchline.append(query);search_button=button('Search',lambda *_:search());searchline.append(search_button);browse.append(searchline)
        filters=Gtk.Box(spacing=8)
        def choice(title,values):
            box=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=4,hexpand=True);box.append(label(title,'caption'))
            control=Gtk.DropDown.new_from_strings(['All '+title.lower()]+[v.replace('_',' ').replace('material','Minimal').replace('image/','').replace('x',' × ') for v in values])
            control.set_hexpand(True);box.append(control);filters.append(box)
            return control,values
        style=choice('Styles',steamgrid_client.STYLES[role]);size=choice('Sizes',steamgrid_client.DIMENSIONS[role]);mime=choice('Formats',steamgrid_client.MIMES)
        browse.append(filters)
        humor=Gtk.CheckButton(label='Include humorous artwork');browse.append(humor)
        listing=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=10)
        grid=Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE,min_children_per_line=2,max_children_per_line=4,column_spacing=12,row_spacing=12,homogeneous=True)
        results=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=10);results.append(listing);results.append(grid)
        scroll=Gtk.ScrolledWindow(vexpand=True,min_content_height=220,hscrollbar_policy=Gtk.PolicyType.NEVER);scroll.set_child(results);browse.append(scroll)
        preview=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=12)
        picture=Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN,can_shrink=True,vexpand=True,height_request=310)
        credit=label('','dim-label');credit.set_wrap(True);preview.append(picture);preview.append(credit)
        stack.add_named(browse,'browse');stack.add_named(preview,'preview');body.append(status);body.append(stack)
        back=button('Back to results',lambda *_:back_to_results());back.set_visible(False)
        more=button('Load more',lambda *_:load_artwork(True));more.set_visible(False)
        apply=button('Use artwork',lambda *_:save(),'suggested-action');apply.set_visible(False)
        footer.append(back);footer.append(more);footer.append(apply)
        def choice_value(pair):
            control,values=pair;index=control.get_selected();return values[index-1] if 0<index<=len(values) else ''
        def request(work,done,token):
            if not current(token):return
            def execute():
                try:result=work();error=None
                except Exception as ex:result=None;error=str(ex)
                def deliver():
                    if not current(token):return False
                    state['loading']=False;search_button.set_sensitive(True)
                    if error:status.set_text(error);more.set_sensitive(True)
                    else:
                        try:done(result)
                        except Exception as ex:status.set_text(str(ex))
                    return False
                GLib.idle_add(deliver)
            pool.submit(execute)
        def clear_results():
            clear(listing)
            while grid.get_first_child():grid.remove(grid.get_first_child())
        def back_to_results():
            state['generation']+=1;state['picked']=None;stack.set_visible_child_name('browse');back.set_visible(False);apply.set_visible(False);more.set_visible(bool(state['assets']))
            status.set_text(title+' · choose an image to preview and apply')
        def select_asset(asset):
            state['generation']+=1;token=state['generation'];status.set_text('Loading full-size preview…');state['picked']=None;more.set_visible(False);apply.set_sensitive(False)
            def ready(data):
                artwork_overrides.dimensions(data)
                picture.set_paintable(Gdk.Texture.new_from_bytes(GLib.Bytes.new(data)))
                state['picked']=(asset,data);credit.set_text(str(asset.get('width','?'))+' × '+str(asset.get('height','?'))+' · '+str((asset.get('author') or {}).get('name','Community artist')))
                stack.set_visible_child_name('preview');back.set_visible(True);apply.set_visible(True);apply.set_sensitive(True);status.set_text('Apply this '+role+' to rtxForge and your selected Steam library.');apply.grab_focus()
            request(lambda:client.download(asset),ready,token)
        def thumbnail(asset,pic,token):
            try:
                data=client.thumbnail(asset);loader=GdkPixbuf.PixbufLoader.new();invalid=[]
                def prepared(loader,w,h):
                    if w*h>40_000_000:invalid.append(True)
                    loader.set_size(192,288 if role=='poster' else 100)
                loader.connect('size-prepared',prepared);loader.write(data);loader.close();pixbuf=loader.get_pixbuf()
                if invalid or pixbuf is None:return
                def paint():
                    if not state['closed'] and self.dialog is dialog and asset in state['assets']:pic.set_paintable(Gdk.Texture.new_for_pixbuf(pixbuf))
                    return False
                GLib.idle_add(paint)
            except Exception:pass
        def render_assets(assets,append,token,page):
            state['page']=page
            if not append:clear_results();state['assets']=[]
            seen={x.get('id') for x in state['assets']}
            for asset in assets:
                if not isinstance(asset,dict) or not asset.get('url') or asset.get('id') in seen:continue
                state['assets'].append(asset);seen.add(asset.get('id'))
                card=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=6)
                pic=FixedArtworkPicture(144,216 if role=='poster' else 82);card.append(pic)
                author=label(str((asset.get('author') or {}).get('name','Community artist')),'caption');author.set_ellipsize(Pango.EllipsizeMode.END);card.append(author)
                control=Gtk.Button();control.set_child(card);control.add_css_class('artwork-preview');control.set_tooltip_text(str(asset.get('width','?'))+' × '+str(asset.get('height','?'))+' · '+author.get_text());control.connect('clicked',lambda _,a=asset:select_asset(a));grid.append(control)
                pool.submit(thumbnail,asset,pic,token)
            status.set_text(str(len(state['assets']))+' '+title.lower()+' · '+state['match']['name'] if state['assets'] else 'No artwork matches these filters. Try another style or size.')
            more.set_visible(bool(assets) and state['page']<100);more.set_sensitive(True)
        def load_artwork(append=False):
            if not state['match']:return
            state['generation']+=1;token=state['generation'];page=state['page']+1 if append else 0
            if not append:clear_results();state['assets']=[];more.set_visible(False)
            status.set_text('Finding '+title.lower()+'…');more.set_sensitive(False);stack.set_visible_child_name('browse');back.set_visible(False);apply.set_visible(False)
            args={'page':page,'style':choice_value(style),'dimensions':choice_value(size),'mime':choice_value(mime),'humor':humor.get_active()};match=state['match']['id']
            request(lambda:client.artwork(match,role,**args),lambda assets:render_assets(assets,append,token,page),token)
        def choose_match(match):state['match']=match;load_artwork()
        def games_ready(matches):
            clear_results();state['assets']=[];state['match']=None;more.set_visible(False)
            exact=[m for m in matches if str(m.get('name','')).casefold()==query.get_text().strip().casefold()]
            if len(exact)==1:choose_match(exact[0]);return
            status.set_text('Choose the matching game.' if matches else 'No matching games. Try another title or upload an image.')
            for match in matches:listing.append(button(str(match.get('name','Unknown game')),lambda *_,m=match:choose_match(m)))
        def search():
            state['generation']+=1;token=state['generation'];term=query.get_text().strip();search_button.set_sensitive(False);status.set_text('Searching games…')
            request(lambda:client.search(term),games_ready,token)
        def save():
            if not state['picked']:return
            asset,data=state['picked']
            try:artwork_overrides.store(self.service.config,self.settings,game,role,data,credit='SteamGridDB · '+str((asset.get('author') or {}).get('name','Community artist')))
            except Exception as ex:status.set_text(str(ex));return
            dialog.close();self.sync_steam_artwork(game=game,refresh=True)
        query.connect('activate',lambda *_:search())
        for control,_ in (style,size,mime):control.connect('notify::selected',lambda *_:load_artwork())
        humor.connect('toggled',lambda *_:load_artwork())
        self._steamgrid_review={'dialog':dialog,'stack':stack,'grid':grid,'state':state,'status':status,'select':select_asset,'back':back_to_results,'search':search,'style':style[0],'more':more}
        search()

    def preview_steamgrid_artwork(self,asset,selected):
        import steamgrid_client
        # Keep the browser dialog open; preview is a child window.
        def ready(data):
            try:
                raw=GLib.Bytes.new(data);texture=Gdk.Texture.new_from_bytes(raw)
            except Exception as error:self.error(str(error));return
            preview=Gtk.Window(title='Artwork preview',transient_for=self,modal=True,default_width=640,default_height=480)
            body=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=12);margins(body,16)
            picture=Gtk.Picture.new_for_paintable(texture);picture.set_content_fit(Gtk.ContentFit.CONTAIN);picture.set_vexpand(True);body.append(picture)
            body.append(button('Use Artwork',lambda *_:(preview.close(),selected(asset,data)),'suggested-action'))
            body.append(button('Cancel',lambda *_:preview.close()))
            preview.set_child(body);preview.present()
        self.start('Loading artwork preview',lambda:steamgrid_client.Client.download(asset),ready)

    def show_extras(self,*_):
        self.show_page('extras')

    def choose_hdr_game(self):
        games=sorted(self.games,key=lambda game:game['name'].casefold())
        if not games:return
        dialog,body,footer=self.open_panel('RenoDX HDR',width=520,height=260)
        group=Adw.PreferencesGroup()
        choice=safe_combo_row(title='Game',subtitle='Open its automatic and custom HDR package controls.',model=Gtk.StringList.new([g['name'] for g in games]),selected=0)
        group.add(choice);body.append(group)
        def open_game(*_):
            game=games[choice.get_selected()];dialog.close();self.details(game);self.detail_pages.set_visible_child_name('Tools')
        footer.append(button('Open HDR controls',open_game));footer.append(button('Cancel',lambda *_:dialog.close()))

    def choose_custom_hdr(self,game):
        if self.options.demo:self.toast('Changing HDR is disabled in preview mode.');return
        chooser=Gtk.FileDialog(title='Choose RenoDX HDR .addon64 or .addon32 file')
        def chosen(dialog,result):
            try:path=dialog.open_finish(result).get_path()
            except GLib.Error:return
            if path:self.review_hdr(game,custom_path=path)
        chooser.open(self,None,chosen)

    def show_diagnostics(self,game):
        import runtime_diagnostics,json
        def ready(report):
            d,b,f=self.open_panel(game['name']+' · NR Diagnosis')
            for observation in report['observations']:b.append(label(observation))
            result=Gtk.Box(spacing=8)
            result.append(label('Visible result: '+report['visual_result'],'heading'))
            b.append(result)
            view=Gtk.TextView(editable=False,cursor_visible=False,monospace=True,wrap_mode=Gtk.WrapMode.WORD_CHAR)
            view.get_buffer().set_text(json.dumps(report,indent=2,ensure_ascii=False))
            scroller=Gtk.ScrolledWindow(min_content_height=240,vexpand=True,hscrollbar_policy=Gtk.PolicyType.NEVER)
            scroller.set_child(view)
            result.append(self.details_button(scroller))
            f.append(button('Refresh',lambda *_:self.show_diagnostics(game)))
        if self.options.demo:
            ready({'observations':['Demo: diagnosis reads the selected game’s settings, exact runtime hashes, and bounded log tail.'],'visual_result':'Not tested'})
        else:self.start('Reading NR evidence',lambda:runtime_diagnostics.inspect(game),ready)

    def choose_extra(self,game,kind):
        import extra_tools
        if kind=='reshade':
            self.start('Preparing ReShade review',lambda:extra_tools.prepare(self.service.config,game,None,kind),self.review_extra)
            return
        chooser=Gtk.FileDialog(title='Import ReShade package' if kind=='reshade-import' else 'Choose .addon64 file')
        filter=Gtk.FileFilter(name='ReShade packages and settings' if kind=='reshade-import' else 'ReShade add-on')
        for pattern in (('*.zip','*.dll','*.addon64','*.addon32','*.ini','*.fx','*.fxh') if kind=='reshade-import' else ('*.addon64',)):
            filter.add_pattern(pattern)
        filters=Gio.ListStore.new(Gtk.FileFilter);filters.append(filter);chooser.set_filters(filters)
        def chosen(dialog,result):
            try:path=dialog.open_finish(result).get_path()
            except GLib.Error:return
            if not path:return
            self.start('Preparing tool review',lambda:extra_tools.prepare(self.service.config,game,path,kind),self.review_extra)
        chooser.open(self,None,chosen)

    def review_extra(self,plan):
        import extra_tools
        changes='\n'.join(('Update ' if change['before'] else 'Add ')+change['path']+'\nSHA-256: '+change['after'] for change in plan['changes'])
        if plan.get('source_name'):changes='Package: '+plan['source_name']+'\n'+changes
        if plan.get('skipped'):changes+='\nNot installed: '+', '.join(plan['skipped'])
        review={'operation':'tool','rows':[{'name':plan['name'],'game':plan.get('game'),'detail':changes}],'blocked':[]}
        self.review_write('tool',review,
            run=lambda _review:extra_tools.apply(self.service.config,plan),
            details=['Install','Add '+extra_tools.KINDS[plan['kind']]],
            note='This native code will run inside the game. The hash identifies the selected file; it does not establish its publisher or safety.',
            trust='I trust the source of this exact file',
            done=lambda _:'Tool installed. Recovery is available in Tools.')

    def review_hdr(self,game,remove=False,custom_path=None):
        import renodx_hdr
        def ready(plan):
            changes='\n'.join(('Remove ' if c['after'] is None else 'Update ' if c['before'] else 'Add ')+c['path']+('\nSHA-256: '+c['after'] if c['after'] else '') for c in plan['changes'])
            if plan.get('custom'):changes='Custom HDR: '+plan['custom']['name']+'\n'+changes
            review={'operation':'tool-restore' if remove else 'tool','rows':[{'name':game['name'],'game':game['game'],'detail':changes}],'blocked':[]}
            self.review_write(review['operation'],review,
                run=lambda _:renodx_hdr.apply(self.service.config,plan),
                details=['Remove RenoDX' if remove else 'Install RenoDX','Keep NR, MFG and unrelated tuning.'],
                note=' '.join(plan.get('notes',[renodx_hdr.NOTICE])),
                trust='I trust the source of this exact file' if plan.get('custom') else None,
                done=lambda result:result['message'])
        self.start('Preparing RenoDX HDR',lambda:renodx_hdr.prepare_remove(self.service.config,game) if remove else renodx_hdr.prepare(self.service.config,game,custom_path),ready)

    @staticmethod
    def nr_model_row(models,subtitle):
        control=row('DLSS 5 model',subtitle)
        buttons=Gtk.Box(spacing=8,valign=Gtk.Align.CENTER)
        choices={}
        for model in models:
            button=Gtk.CheckButton(label=model['label'].replace(' DLSS 5 (',' · ').rstrip(')'))
            if choices:button.set_group(next(iter(choices.values())))
            choices[model['id']]=button
            buttons.append(button)
        choices['new'].set_active(True)
        control.add_suffix(buttons)
        return control,choices

    def populate_feeder_character(self, group, status, game, settings):
        import feeder_character
        group.set_title('Feeder NR passes')
        group.set_description('Each pass processes the whole frame. Character enables the mask so Skin detail can affect detected people.')
        if not settings['available']:
            status.set_title('Pass roles')
            status.set_subtitle(settings.get('reason', ''))
            return
        group.remove(status)
        options = settings['options']
        pass_row = safe_combo_row(title='Pass', model=Gtk.StringList.new([f"Pass {item['number']}" for item in options]))
        role = safe_combo_row(title='Role', model=Gtk.StringList.new(['Standard', 'Character']))
        skin = row('Skin detail')
        scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, -1, 1, .01)
        scale.set_size_request(180, -1)
        scale.set_valign(Gtk.Align.CENTER)
        scale.update_property([Gtk.AccessibleProperty.LABEL], ['Skin detail for the selected pass'])
        skin.add_suffix(scale)
        action = row('Apply next launch')
        working = False

        def selection():
            option = settings['options'][pass_row.get_selected()]
            character = role.get_selected() == 1
            value = scale.get_value()
            value = -1.0 if value < 0 else value
            tuning = character != option['character'] or character and abs(value - option['skin']) > .005
            return option, character, value, tuning

        def refresh(*_):
            option, character, value, tuning = selection()
            count, number = settings['passes'], option['number']
            blocked = settings.get('reason')
            locked = working or bool(blocked)
            pass_row.set_subtitle(f"{count} of {len(options)} full-frame passes configured.")
            role.set_subtitle('Copies the main pass’s model settings before assigning this pass its own settings.'
                              if option['inherited'] and tuning else
                              'Passes that follow the main settings also use this role.' if number == 1 else '')
            skin.set_visible(character)
            skin.set_subtitle('Stock' if value < 0 else f'Selected · {value:.2f}')
            action.set_subtitle(blocked or (f'Full-frame passes · {count} → {number}. Extra passes can lower frame rate.'
                                          if number > count else 'Saves the selected pass settings for the next launch.'))
            for control in (pass_row, role, scale):
                control.set_sensitive(not locked)
            apply_button.set_sensitive(not locked and (number > count or tuning))

        def select_pass(*_):
            option = settings['options'][pass_row.get_selected()]
            role.set_selected(int(option['character']))
            scale.set_value(option['skin'])
            refresh()

        def ready(result, current, error):
            nonlocal working, settings
            working = False
            if current and current.get('available'):
                settings = current
                select_pass()
            else:
                refresh()
            action.set_subtitle(error or result['message'])
            return False

        def apply(*_):
            nonlocal working
            if working or self.busy:
                return
            option, character, value, _ = selection()
            working = True
            refresh()
            number = option['number']
            action.set_subtitle(f'Saving Pass {number}…')
            stamp = settings['stamp']

            def work():
                try:
                    result = feeder_character.apply(self.service.config, game, stamp,
                                                    value if character else None, number, character)
                except Exception as error:
                    GLib.idle_add(ready, None, None, str(error))
                else:
                    GLib.idle_add(ready, result, feeder_character.snapshot(self.service.config, game), None)
            threading.Thread(target=work, daemon=False).start()

        apply_button = button('Save pass role', apply, 'suggested-action')
        apply_button.set_valign(Gtk.Align.CENTER)
        action.add_suffix(apply_button)
        for control in (pass_row, role, skin, action):
            group.add(control)
        pass_row.connect('notify::selected', select_pass)
        role.connect('notify::selected', refresh)
        scale.connect('value-changed', refresh)
        select_pass()

    def populate_nr_addons(self,body,game):
        """Split Render roles, pinned builds and a shared DLSS 5 model."""
        import nr_install
        enabled=nr_addons.enabled()
        group=Adw.PreferencesGroup(title='Split Render',visible=enabled,
            description='Render the environment and characters with DLSS 5 NR, with a separate character pass where supported.'
            if enabled else 'New setups are paused. You can remove the existing setup here.')
        body.append(group)
        status=row('Split Render','Checking…');group.add(status)
        if self.options.demo:status.set_subtitle('Split Render is checked in the installed app.');return
        def load():
            try:result=(nr_install.catalog_view(self.service.config,game),nr_install.status(game))
            except Exception as error:result=error
            GLib.idle_add(show,result)
        def show(result):
            if isinstance(result,Exception):status.set_subtitle(str(result));return
            catalog,current=result
            if not enabled and not current.get('installed'):return
            group.set_visible(True)
            addons=catalog['addons'];models=catalog['models']
            # Where Skynizz runs NR, it is the world: the Environment slot's only choice.
            runtime=catalog.get('runtime_nr') or current.get('runtime_nr')
            world=(runtime or {}).get('name') or nr_addons.runtime_name(game)
            name=lambda key:world if key==nr_addons.RUNTIME else next((a['name'] for a in addons if a['id']==key),key or '')
            if current.get('installed'):
                setup=current.get('setup') or {}
                text=' · '.join(f"{title}: {name(setup[slot]['addon'])}" for slot,title in
                                (('environment','Environment'),('character','Character detail')) if setup.get(slot))
                environment=setup.get('environment') or {}
                character=setup.get('character') or {}
                if environment.get('addon')==nr_addons.RUNTIME:text+=f' · DLSS 5 model shared with {world}'
                else:
                    model=environment.get('model') or character.get('model') or 'new'
                    text+=' · '+next((m['label'] for m in models if m['id']==model),model)
                changed=len(current.get('changed') or [])
                status.set_subtitle('Installed · '+text+(f' · {changed} file(s) changed since install' if changed else ''))
                remove=row('Restore original files','Puts back the files and ReShade settings changed by Split Render.')
                action=button('Remove Split Render',lambda *_:self.review_nr(game,None,remove=True));action.set_valign(Gtk.Align.CENTER);remove.add_suffix(action);group.add(remove)
                return
            if reason:=catalog.get('blocked'):
                if feeder:=catalog.get('feeder_character'):
                    self.populate_feeder_character(group,status,game,feeder)
                else:status.set_subtitle(reason)
                return
            status.set_subtitle('Not installed in this game.')
            combos=list(catalog['combos'].values())
            preset=safe_combo_row(title='Preset',subtitle='Create and customize setups in Presets.',
                model=Gtk.StringList.new(['Recommended for this game']+[value['name'] for value in combos]),selected=0)
            group.add(preset)
            def setup():
                index=preset.get_selected()
                chosen=combos[index-1] if 0<index<=len(combos) else current.get('default') or {}
                return {slot:chosen[slot] for slot in nr_addons.SLOTS if chosen.get(slot)}
            action=row('Install Split Render','Review what this game will use before installing.')
            install=button('Review installation',lambda *_:self.review_nr(game,setup()),'suggested-action')
            install.set_valign(Gtk.Align.CENTER);action.add_suffix(install);group.add(action)
            def check(*_):
                result=nr_addons.check(game,setup())
                status.set_subtitle(('Available to review.' if result['verified'] else 'Available to review · pairing unverified.')
                                    if result['ok'] else result['reason'])
                install.set_sensitive(result['ok'] and not self.busy)
            preset.connect('notify::selected',check);check()
        threading.Thread(target=load,daemon=True).start()

    def review_nr(self,game,setup,remove=False):
        import nr_install
        family=(self.hardware_info or {}).get('family') or 'ada'
        def ready(plan):
            changes='\n'.join(('Remove ' if c['after'] is None else 'Update ' if c['before'] else 'Add ')+c['path']+('\nSHA-256: '+c['after'] if c['after'] else '') for c in plan['changes'])
            review={'operation':'tool-restore' if remove else 'tool','rows':[{'name':game['name'],'game':game['game'],'detail':changes}],'blocked':[]}
            self.review_write(review['operation'],review,
                run=lambda _:nr_install.apply(self.service.config,plan),
                details=['Remove Split Render' if remove else 'Install Split Render','Existing game files and your ReShade settings are kept; only recorded keys are restored.'],
                note=' '.join(plan.get('notes',[])) or None,
                done=lambda result:result['message'])
        self.start('Preparing Split Render',lambda:nr_install.prepare_remove(self.service.config,game) if remove else nr_install.prepare(self.service.config,game,setup,family),ready)

    def nr_install_picker(self,changed):
        from copy import deepcopy
        import nr_addons
        try:catalog=nr_addons.catalog_view(self.service.config)
        except (OSError, ValueError, RuntimeError) as error:
            return row('Split Render setup',user_messages.friendly_error(str(error)))

        group=Adw.PreferencesGroup()
        combos=list(catalog['combos'].values())
        names={item['id']:item['name'].split(' (',1)[0] for item in catalog['addons']}
        presets=safe_combo_row(title='Preset',model=Gtk.StringList.new(
            ['Choose manually','Auto · match each game',*[combo['name'] for combo in combos]]),selected=0)
        group.add(presets)
        roles={}
        for slot,title in (('environment','Environment'),('character','Character detail')):
            field=safe_combo_row(title=title,model=Gtk.StringList.new(['None',*names.values()]),selected=0)
            group.add(field)
            roles[slot]=field
        details=row('Setup details')
        details.set_visible(False)
        group.add(details)

        model_row,models=self.nr_model_row(catalog['models'],'Both passes share a model. Skynizz NR keeps its installed model.')
        group.add(model_row)

        manual_model='new'
        syncing=False
        def update(*_):
            if syncing:return
            index=presets.get_selected()
            model=next(key for key,button in models.items() if button.get_active())
            if index==1:
                changed({'auto':True,'model':model})
                return
            if index>=2:
                setup=deepcopy(combos[index-2])
                for slot in roles:
                    if setup.get(slot) and setup[slot]['addon']!='optiscaler':
                        setup[slot]['model']=model
                changed({'setup':setup,'adapt':True})
                return
            setup={}
            for slot,field in roles.items():
                selected=field.get_selected()
                if selected:setup[slot]={'addon':list(names)[selected-1],'model':model}
            changed({'setup':setup,'adapt':False} if setup else None)

        def select_preset(*_):
            nonlocal syncing
            index=presets.get_selected()
            for field in roles.values():field.set_visible(index==0)
            details.set_visible(index!=0)
            model=manual_model
            if index==1:details.set_subtitle('Choose a compatible setup for each game. Review shows the passes each game will use.')
            if index>=2:
                combo=combos[index-2]
                world=(combo.get('environment') or {})
                character=(combo.get('character') or {})
                model=world.get('model') or character.get('model') or 'new'
                details.set_subtitle(f"Environment: {names.get(world.get('addon'),'Installed NR')} · "
                                     f"Character detail: {names.get(character.get('addon'),'None')}")
            syncing=True
            models.get(model,models['new']).set_active(True)
            syncing=False
            update()

        def select_model(button,model):
            nonlocal manual_model
            if syncing or not button.get_active():return
            if presets.get_selected()<2:manual_model=model
            update()

        presets.connect('notify::selected',select_preset)
        for field in roles.values():field.connect('notify::selected',update)
        for model,button in models.items():button.connect('toggled',select_model,model)
        return group

    def choose_nr_games(self, *, remove=False):
        import nr_install
        if self.busy or self.options.demo or (not remove and not nr_addons.enabled()):return
        dialog=Adw.AlertDialog(heading='Remove Split Render' if remove else 'Set up Split Render',
            body='Choose games with Split Render installed. Close those games before removing it.' if remove
            else 'Choose a setup to see compatible games. Review confirms what each game will use.')
        wide=not remove and self.get_width()>=820
        dialog.set_content_width(min(880,self.get_width()-64) if wide else 560)
        dialog.add_response('cancel','Cancel')
        dialog.add_response('review','Review selection')
        dialog.set_response_appearance('review',Adw.ResponseAppearance.SUGGESTED)
        catalog=sorted(self.games,key=lambda game:game['name'].casefold())
        config=self.service.config
        family=(self.hardware_info or {}).get('family') or 'ada'
        choice=None
        chosen=set()
        entries=[]
        checking=closed=bulk=False
        revision=0
        failure=''
        body=Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL if wide else Gtk.Orientation.VERTICAL,spacing=24)
        search=Gtk.SearchEntry(placeholder_text='Search games')
        count=label('0 selected','dim-label')
        select_all=ActionButton('Select all','edit-select-all-symbolic')
        reset=ActionButton('Clear selection','edit-clear-symbolic')
        reset.set_tooltip_text('Deselect all games, including games outside the current search.')
        actions=Gtk.Box(spacing=8)
        actions.append(select_all);actions.append(reset)
        empty=label('','dim-label')
        notice=label('','dim-label')
        notice.set_visible(False)
        listing=Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        listing.add_css_class('boxed-list')
        scroll=Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,propagate_natural_height=True,
                                  max_content_height=350 if wide else 220)
        scroll.set_child(listing)

        def update(*_):
            count.set_label(f'{len(chosen)} selected')
            select_all.set_sensitive(any(entry.get_visible() and not check.get_active() for entry,check,_ in entries))
            reset.set_sensitive(bool(chosen))
            dialog.set_response_enabled('review',(remove or choice is not None) and not checking and not failure and bool(chosen))

        def filter_games(*_):
            query=search.get_text().strip().casefold()
            any_visible=False
            for entry,_,game in entries:
                visible=not checking and not failure and query in game['name'].casefold()
                entry.set_visible(visible)
                any_visible|=visible
            select_all.set_label('Select all results' if query else 'Select all')
            scroll.set_visible(any_visible)
            empty.set_visible(not any_visible)
            empty.set_label(failure or (('Finding installed setups…' if remove else 'Checking compatible games…') if checking else
                'There are no scanned games in your library.' if not catalog else
                ('No scanned games have Split Render installed.' if remove else 'No games support this setup.') if not entries
                else 'No games match your search.'))
            update()

        def toggle(check,game,entry):
            if check.get_active():chosen.add(game['game'])
            else:chosen.discard(game['game'])
            if check.get_active():entry.add_css_class('game-selected')
            else:entry.remove_css_class('game-selected')
            if not bulk:update()

        def set_checks(active):
            nonlocal bulk
            bulk=True
            if not active:chosen.clear()
            for entry,check,_ in entries:
                if not active or entry.get_visible():check.set_active(active)
            bulk=False
            update()

        def set_rows(matches):
            clear(listing)
            entries.clear()
            for index,summary in matches:
                game=catalog[index]
                entry=self.review_entry(game['name'],summary or game.get('source') or '',game=game)
                entry.set_subtitle_lines(2)
                entry.add_css_class('split-render-game')
                check=Gtk.CheckButton(active=game['game'] in chosen,valign=Gtk.Align.CENTER)
                if check.get_active():entry.add_css_class('game-selected')
                check.update_property([Gtk.AccessibleProperty.LABEL],[game['name']])
                check.connect('toggled',toggle,game,entry)
                entry.add_suffix(check)
                entry.set_activatable_widget(check)
                listing.append(entry)
                entries.append((entry,check,game))
            filter_games()

        def selected(value):
            nonlocal choice,checking,revision,failure
            choice=value
            revision+=1
            current=revision
            failure=''
            notice.set_visible(False)
            checking=remove or value is not None
            if not checking:
                set_rows([(index,'') for index in range(len(catalog))])
                return
            filter_games()

            def finish(matches,error):
                nonlocal checking,failure
                if closed or revision!=current:return False
                checking=False
                failure=error
                if not failure:
                    before=len(chosen)
                    chosen.intersection_update(catalog[item['index']]['game'] for item in matches)
                    removed=before-len(chosen)
                    if removed:
                        notice.set_label('1 game was deselected because it cannot use this setup.' if removed==1 else
                            f'{removed} games were deselected because they cannot use this setup.')
                        notice.set_visible(True)
                    set_rows([(item['index'],item['summary']) for item in matches])
                else:filter_games()
                return False

            def work():
                try:matches=nr_install.match_batch(config,catalog,value,family,remove=remove)
                except (OSError,ValueError,RuntimeError) as error:
                    summary='Could not find installed setups.' if remove else 'Could not check compatibility.'
                    GLib.idle_add(finish,[],f'{summary} {user_messages.friendly_error(str(error))}')
                else:GLib.idle_add(finish,matches,'')

            def check_latest():
                if not closed and revision==current:threading.Thread(target=work,daemon=True).start()
                return False
            GLib.timeout_add(160,check_latest)

        def section_heading(text,icon):
            heading=Gtk.Box(spacing=8)
            heading.append(Gtk.Image.new_from_icon_name(icon))
            heading.append(label(text,'heading'))
            return heading

        if not remove:
            setup=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=8,valign=Gtk.Align.START)
            if wide:setup.set_size_request(296,-1)
            setup.append(section_heading('Setup','preferences-system-symbolic'))
            setup.append(self.nr_install_picker(selected))
            body.append(setup)
        game_column=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=8,hexpand=True)
        game_heading=section_heading('Games','input-gaming-symbolic')
        count.set_hexpand(True);count.set_halign(Gtk.Align.END)
        game_heading.append(count)
        for child in (game_heading,search,actions,scroll,empty,notice):game_column.append(child)
        body.append(game_column)
        search.connect('search-changed',filter_games)
        select_all.connect('clicked',lambda *_:set_checks(True))
        reset.connect('clicked',lambda *_:set_checks(False))
        dialog.set_extra_child(body)
        if remove:selected(None)
        else:set_rows([(index,'') for index in range(len(catalog))])
        def response(_,key):
            nonlocal closed
            closed=True
            if key=='review' and (remove or choice is not None) and not checking and not failure:
                self.review_nr_batch([game for game in catalog if game['game'] in chosen],choice,remove=remove)
        dialog.connect('response',response)
        dialog.present(self)

    def review_nr_batch(self,games,choice,*,remove=False,rescan_on_close=False):
        import nr_install
        config=self.service.config
        family=(self.hardware_info or {}).get('family') or 'ada'
        def prepare():
            result=nr_install.prepare_batch(config,games,choice,family,remove=remove)
            return dict(result, title='Review Split Render removal' if remove else 'Review Split Render', rows=[
                {'name':p['name'],'game':p['game'],'subtitle':p.get('selection') or 'Remove the recorded setup.',
                 'detail':nr_install.describe_changes(p)}
                for p in result['plans']])
        def message(result):
            return '\n'.join([result['message'],*result['errors']])
        flow=self.review_write('remove-nr-addons' if remove else 'nr-addons',
                               prepare=prepare,run=lambda review:nr_install.apply_batch(config,review),
                               details=['Review the file changes for each selected game.'],done=message)
        if flow:flow.rescan_on_close=rescan_on_close

    def review_extra_restore(self,record):
        import extra_tools
        review={'operation':'tool-restore','rows':[{'name':record['name'],'game':record.get('game'),'detail':'Changed files will be refused. Game saves and other tools are preserved.'}],'blocked':[]}
        self.review_write('tool-restore',review,
            run=lambda _review:extra_tools.restore(self.service.config,record['path']),
            details=['Restore','This tool’s original files'],
            done=lambda _:'Tool restored.')

    def show_packages(self,*_):
        return show_packages(self)

    def select_package(self,provider,values):
        if self.busy:raise ValueError('Wait for the current operation to finish.')
        self.settings.update(values);self.settings['runtime_provider']=provider
        self.nr_only.set_enabled(provider in ('skynizz','dlss-unlocked','custom'))
        def ready(*_):
            if self.selected_game_ids:self.launch_action('install',visual_settings=dict(self.settings))
            else:self.toast('Package selected. Select games, then choose Install Features.')
        if self.options.demo:ready()
        else:self.start('Saving package choice',lambda:library_media.save_settings(self.service.config,self.settings),ready)

    def set_start_page(self,page):
        self.settings['start_page']=page
        if not self.options.demo:library_media.save_settings(self.service.config,self.settings)

    def set_ui_mode(self,mode,persist=True):
        if mode not in ('classic','new'):mode='classic'
        if self.busy and persist:self.toast('Finish the current operation before switching interfaces.');return
        width,height=self.get_default_size()
        if self._new_stack is not None:
            self._new_stack.remove(self._canonical_library)
            self._new_stack=None
        self.set_content(None)
        if mode=='new':
            self._new_shell,self._new_stack=new_shell(self,self._canonical_library)
            self.set_content(self._new_shell)
        else:self.set_content(self._canonical_library);self._new_shell=None
        self.set_default_size(width if width>1 else 1280,height if height>1 else 820)
        self.settings['ui_mode']=mode
        if persist and not self.options.demo:library_media.save_settings(self.service.config,self.settings)
        GLib.idle_add(self.update_library_spacing)

    def toggle_compact_header(self,*_):
        self.settings['compact_header']=not self.settings.get('compact_header',True)
        self.settings['compact_header_chosen']=True
        self._collapse_library_header(self._library_scroll_adjustment)
        if not self.options.demo:library_media.save_settings(self.service.config,self.settings)

    def title_button(self,icon,title,callback):
        b=Gtk.Button(icon_name=icon);b.set_tooltip_text(title);b.update_property([Gtk.AccessibleProperty.LABEL],[title]);b.add_css_class('title-action');b.connect('clicked',callback);return b

    def _clear_library_ghost_slots(self):
        flow=getattr(
            self,
            'flow',
            None,
        )

        ghosts=list(
            getattr(
                self,
                'ghost_slots',
                [],
            )
        )

        if flow is not None:
            for entry in ghosts:
                wrapper=entry.get(
                    'wrapper'
                )

                if (
                    wrapper is not None
                    and wrapper.get_parent() is flow
                ):
                    flow.remove(
                        wrapper
                    )

        self.ghost_slots=[]


    def _sync_library_ghost_slots(
        self,
        slot_count,
        visible_count,
        view,
    ):
        """Keep the final gallery row structurally full without fake games."""

        if (
            view=='list'
            or slot_count<=0
            or visible_count<=0
        ):
            desired=0
        else:
            desired=(
                slot_count
                - (
                    visible_count
                    % slot_count
                )
            ) % slot_count

        current=list(
            getattr(
                self,
                'ghost_slots',
                [],
            )
        )

        reusable=(
            len(current)==desired
            and all(
                entry.get(
                    'view'
                )==view
                and entry.get(
                    'wrapper'
                ) is not None
                and entry[
                    'wrapper'
                ].get_parent() is self.flow
                for entry in current
            )
        )

        if reusable:
            return current

        self._clear_library_ghost_slots()

        for _index in range(
            desired
        ):
            ghost=FixedLibraryCard(
                orientation=Gtk.Orientation.VERTICAL,
            )

            ghost.add_css_class(
                'library-ghost-card'
            )
            ghost.set_sensitive(
                False
            )
            ghost.set_overflow(
                Gtk.Overflow.HIDDEN
            )

            center=Gtk.CenterBox()
            center.set_hexpand(
                True
            )
            center.set_vexpand(
                True
            )

            icon=Gtk.Image.new_from_icon_name(
                'applications-games-symbolic'
            )
            icon.set_pixel_size(
                22
            )
            icon.add_css_class(
                'library-ghost-icon'
            )

            center.set_center_widget(
                icon
            )
            ghost.append(
                center
            )

            self.flow.insert(
                ghost,
                -1,
            )

            wrapper=ghost.get_parent()
            wrapper.set_halign(
                Gtk.Align.START
            )
            wrapper.set_valign(
                Gtk.Align.START
            )
            wrapper.set_hexpand(
                False
            )
            wrapper.set_vexpand(
                False
            )

            self.ghost_slots.append(
                {
                    'view':view,
                    'widget':ghost,
                    'wrapper':wrapper,
                }
            )

        return list(
            self.ghost_slots
        )


    def _library_viewport_changed(
        self,
        adjustment,
        *_,
    ):
        """Schedule gallery geometry when the visible viewport changes."""

        width=int(
            round(
                adjustment.get_page_size()
            )
        )

        if width<=1:
            return

        if width==getattr(
            self,
            '_library_viewport_width',
            0,
        ):
            return

        self._library_viewport_width=width

        # Coalesce resize bursts. The eventual layout reads page_size
        # again, so it always solves against the newest allocation.
        if getattr(
            self,
            '_library_resize_source',
            0,
        ):
            return

        self._library_resize_source=GLib.idle_add(
            self._apply_library_viewport_resize
        )

    def _apply_library_viewport_resize(self):
        self._library_resize_source=0

        self.update_library_spacing()

        return False

    def _library_vertical_extent_changed(
        self,
        *_,
    ):
        """Re-solve gallery width when overlay scrollbar state changes."""

        if getattr(
            self,
            '_library_resize_source',
            0,
        ):
            return

        self._library_resize_source=GLib.idle_add(
            self._apply_library_viewport_resize
        )


    def update_library_spacing(self,*_):
        """Fit the preferred 3–9 columns to a readable live viewport."""

        flow=getattr(
            self,
            'flow',
            None,
        )

        if flow is None:
            return False

        view=self.settings.get(
            'library_view',
            'posters',
        )

        entries=[
            entry
            for entry in getattr(
                self,
                'cards',
                {},
            ).values()
            if entry.get(
                'wrapper'
            ) is not None
        ]

        # Always clear old per-row remainder corrections first.
        for entry in entries:
            wrapper=entry[
                'wrapper'
            ]
            wrapper.set_margin_start(
                0
            )
            wrapper.set_margin_end(
                0
            )

        # --------------------------------------------------------
        # LIST VIEW
        # --------------------------------------------------------

        if view=='list':
            self._clear_library_ghost_slots()
            return False

        scroll=getattr(
            self,
            'library_scroll',
            None,
        )

        if scroll is None:
            return False

        # --------------------------------------------------------
        # REAL VIEWPORT AUTHORITY
        # --------------------------------------------------------

        hadj=scroll.get_hadjustment()

        viewport_width=(
            int(
                round(
                    hadj.get_page_size()
                )
            )
            if hadj is not None
            else 0
        )

        if viewport_width<=1:
            viewport_width=int(
                scroll.get_width()
            )

            vscroll=scroll.get_vscrollbar()

            if (
                vscroll is not None
                and vscroll.get_visible()
                and vscroll.get_width()>0
            ):
                viewport_width=max(
                    1,
                    viewport_width
                    - vscroll.get_width(),
                )

        if viewport_width<=1:
            return False

        # The adjustment is the full content viewport. Overlay scrollbars do
        # not consume layout width; reserve equal insets on both sides only.
        OUTER_INSET=self.page_side_margin(viewport_width)
        self.apply_page_margins(OUTER_INSET)
        usable_width=max(1,viewport_width-OUTER_INSET*2)

        # As many columns as fit at the slider's size; the solver below then
        # widens them so the row ends flush with the edge (Windows
        # ApplyGridMetrics: 212 px posters / 300 px capsules at 100%).
        preferred_gap=16
        preferred_width=(300 if view=='capsules' else 212)*self.library_art_scale()/100
        slot_count=max(1,int((usable_width+preferred_gap)//(preferred_width+preferred_gap)))
        visible_entries=[
            entry
            for entry in entries
            if entry[
                'wrapper'
            ].get_visible()
        ]
        # Never ask cards to be narrower than their own content allows (title,
        # source and test pills): fewer columns rather than a clipped row.
        content_minimum=0
        for entry in visible_entries[:12]:
            text=entry.get('text')
            if text is not None:content_minimum=max(content_minimum,text.measure(Gtk.Orientation.HORIZONTAL,-1)[0])
        content_minimum+=12
        while slot_count>1 and (usable_width-preferred_gap*(slot_count-1))//slot_count<content_minimum:
            slot_count-=1

        for entry in entries:
            entry[
                'widget'
            ].remove_css_class(
                'library-stripe-a'
            )
            entry[
                'widget'
            ].remove_css_class(
                'library-stripe-b'
            )

        for index,entry in enumerate(
            visible_entries
        ):
            entry[
                'widget'
            ].add_css_class(
                'library-stripe-a'
                if index%2==0
                else 'library-stripe-b'
            )

        visible_count=len(
            visible_entries
        )

        ghosts=self._sync_library_ghost_slots(
            slot_count,
            visible_count,
            view,
        )

        # Every Poster/Wide slot has exactly the same allocation.
        # Card dimensions remain dynamically calculated from the viewport.
        flow.set_homogeneous(
            False
        )
        flow.set_min_children_per_line(
            slot_count
        )
        flow.set_max_children_per_line(
            slot_count
        )
        flow.set_row_spacing(
            16
        )
        flow.set_margin_start(
            OUTER_INSET
        )
        flow.set_margin_end(
            OUTER_INSET
        )
        flow.set_hexpand(
            False
        )
        flow.set_halign(
            Gtk.Align.START
        )

        # --------------------------------------------------------
        # VIEWPORT-SCALED CARD SIZE
        # --------------------------------------------------------

        (
            _art_value,
            _preferred_art_width,
            _preferred_art_height,
            info_height,
            _preferred_total_height,
            ratio,
        )=self.library_card_geometry(
            100,
            view,
        )

        # Fixed slot count is authoritative. Cards simply consume the
        # available viewport width evenly.
        #
        # Prefer the normal visual gap when there is room. At unusually
        # narrow widths the gap compresses before the slot count changes.
        minimum_workable_card=24

        if slot_count>1:
            maximum_gap_that_fits=max(
                0,
                (
                    usable_width
                    - (
                        minimum_workable_card
                        * slot_count
                    )
                )
                // (
                    slot_count-1
                ),
            )

            base_gap=min(
                preferred_gap,
                maximum_gap_that_fits,
            )
        else:
            base_gap=0

        card_width=max(
            5,
            (
                usable_width
                - (
                    base_gap
                    * (
                        slot_count-1
                    )
                )
            )
            // slot_count,
        )

        actual_art_width=max(
            1,
            card_width-10,
        )

        actual_art_height=max(
            1,
            int(
                round(
                    actual_art_width
                    / ratio
                )
            ),
        )

        # The row always spans exactly between the two 16px insets.
        spare_width=max(
            0,
            usable_width
            - (
                card_width
                * slot_count
            ),
        )

        if slot_count>1:
            dynamic_gap=(
                spare_width
                // (
                    slot_count-1
                )
            )

            remainder=(
                spare_width
                - (
                    dynamic_gap
                    * (
                        slot_count-1
                    )
                )
            )
        else:
            dynamic_gap=0
            remainder=0

        flow.set_column_spacing(
            dynamic_gap
        )

        # Compact physical cards must retain the wrapped-title behavior
        # regardless of the saved slider value.
        compact_titles=(
            actual_art_width
            < 112
        )

        if compact_titles:
            info_height=max(
                info_height,
                62,
            )

        if actual_art_width < 92:
            title_class='art-title-xs'
        elif actual_art_width < 120:
            title_class='art-title-sm'
        elif actual_art_width < 152:
            title_class='art-title-md'
        else:
            title_class='art-title-lg'

        title_classes=(
            'art-title-xs',
            'art-title-sm',
            'art-title-md',
            'art-title-lg',
        )

        provisional_height=(
            actual_art_height
            + info_height
            + 7
        )

        # --------------------------------------------------------
        # APPLY ONE REAL-CARD TEMPLATE
        # --------------------------------------------------------

        for entry in entries:
            wrapper=entry[
                'wrapper'
            ]
            card=entry[
                'widget'
            ]
            overlay=entry.get(
                'overlay'
            )
            click=entry.get(
                'click'
            )
            picture=entry[
                'picture'
            ]
            text_box=entry.get(
                'text'
            )
            title=entry.get(
                'title'
            )

            wrapper.set_size_request(
                card_width,
                provisional_height,
            )
            wrapper.set_halign(
                Gtk.Align.START
            )
            wrapper.set_valign(
                Gtk.Align.START
            )
            wrapper.set_hexpand(
                False
            )
            wrapper.set_vexpand(
                False
            )

            if isinstance(
                card,
                FixedLibraryCard,
            ):
                card.fixed_width=(
                    card_width
                )
                card.fixed_height=(
                    provisional_height
                )

            card.set_size_request(
                card_width,
                provisional_height,
            )
            card.set_halign(
                Gtk.Align.FILL
            )
            card.set_valign(
                Gtk.Align.START
            )
            card.set_hexpand(
                True
            )
            card.set_vexpand(
                False
            )

            if overlay is not None:
                overlay.set_size_request(
                    actual_art_width,
                    actual_art_height,
                )
                overlay.set_halign(
                    Gtk.Align.FILL
                )
                overlay.set_hexpand(
                    True
                )

            if click is not None:
                click.set_size_request(
                    actual_art_width,
                    actual_art_height,
                )
                click.set_halign(
                    Gtk.Align.FILL
                )
                click.set_hexpand(
                    True
                )

            picture.cover_width=(
                actual_art_width
            )
            picture.cover_ratio=ratio
            picture.set_size_request(
                actual_art_width,
                actual_art_height,
            )
            picture.set_halign(
                Gtk.Align.FILL
            )
            picture.set_hexpand(
                True
            )

            card_for_scale=entry.get(
                'widget'
            )

            card_scale_class={
                'art-title-xs':'art-card-xs',
                'art-title-sm':'art-card-sm',
                'art-title-md':'art-card-md',
                'art-title-lg':'art-card-lg',
            }.get(
                title_class,
                'art-card-lg',
            )

            if card_for_scale is not None:
                for css_class in (
                    'art-card-xs',
                    'art-card-sm',
                    'art-card-md',
                    'art-card-lg',
                ):
                    card_for_scale.remove_css_class(
                        css_class
                    )

                card_for_scale.add_css_class(
                    card_scale_class
                )

            if title is not None:
                for css_class in title_classes:
                    title.remove_css_class(
                        css_class
                    )

                title.add_css_class(
                    title_class
                )

                # Keep title space compact even when one name is unusually long.
                title.set_wrap(True)
                title.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
                title.set_lines(2)
                title.set_vexpand(True)
                title.set_valign(Gtk.Align.FILL)
                title.set_yalign(0.5)
                title.set_single_line_mode(
                    False
                )
                title.set_width_chars(
                    1
                )
                title.set_max_width_chars(
                    1
                )
                title.set_ellipsize(
                    Pango.EllipsizeMode.END
                )
                title.set_size_request(
                    -1,
                    -1,
                )
                title.set_hexpand(
                    True
                )
                title.queue_resize()

            meta_row=entry.get('meta_row')
            if meta_row is not None:
                meta_row.set_orientation(Gtk.Orientation.HORIZONTAL)
                meta_row.set_homogeneous(False)
                test=entry['test_meta']
                tested=test.get_visible()
                test.set_halign(Gtk.Align.START)
                test.set_fixed_width(28)
                test._label.set_visible(False)
                test._content.set_margin_start(7);test._content.set_margin_end(7)
                status=entry['meta']
                status.set_halign(Gtk.Align.START)
                status_width=max(28,min(132,card_width-28-(34 if tested else 0)))
                status.set_fixed_width(status_width)
                status._label.set_visible(status_width>=86)
                status.set_tooltip_text(status._label.get_text().title())
                status._content.set_margin_start(7 if status_width<86 else 9)
                status._content.set_margin_end(7 if status_width<86 else 8)

            if text_box is not None:
                text_box.set_size_request(
                    -1,
                    -1,
                )
                text_box.set_halign(
                    Gtk.Align.FILL
                )
                text_box.set_hexpand(
                    True
                )
                text_box.queue_resize()

            entry[
                'size'
            ]=(
                actual_art_width,
                actual_art_height,
            )

        # --------------------------------------------------------
        # PRESERVE "TALLEST CARD WINS"
        # --------------------------------------------------------

        for offset in range(0,len(visible_entries),slot_count):
            group=visible_entries[offset:offset+slot_count]
            measured=[]
            for entry in group:
                title=entry.get('title')
                if title is None:continue
                title.set_attributes(None)
                layout=title.create_pango_layout(title.get_text())
                layout.set_width(-1)
                measured.append((title,layout.get_pixel_size()[0]))
            available=max(1,card_width-36)
            if any(width>available for _,width in measured):
                for title,width in measured:
                    if width*1.15<=available:
                        attrs=Pango.AttrList();attrs.insert(Pango.attr_scale_new(1.15));title.set_attributes(attrs)
        tallest_footer=info_height

        for entry in visible_entries:
            text_box=entry.get(
                'text'
            )

            if text_box is None:
                continue

            (
                _minimum,
                natural,
                _minimum_baseline,
                _natural_baseline,
            )=text_box.measure(
                Gtk.Orientation.VERTICAL,
                card_width-4,
            )

            tallest_footer=max(
                tallest_footer,
                natural,
            )

        uniform_height=(
            actual_art_height
            + tallest_footer
            + 7
        )

        for entry in entries:
            wrapper=entry[
                'wrapper'
            ]
            card=entry[
                'widget'
            ]
            text_box=entry.get(
                'text'
            )

            if text_box is not None:
                text_box.set_size_request(
                    -1,
                    tallest_footer,
                )
                text_box.set_vexpand(
                    False
                )

            if isinstance(
                card,
                FixedLibraryCard,
            ):
                card.fixed_width=(
                    card_width
                )
                card.fixed_height=(
                    uniform_height
                )

            card.set_size_request(
                card_width,
                uniform_height,
            )

            wrapper.set_size_request(
                card_width,
                uniform_height,
            )

        # Ghosts occupy exactly the same complete card slot.
        for ghost in ghosts:
            wrapper=ghost[
                'wrapper'
            ]
            card=ghost[
                'widget'
            ]

            wrapper.set_margin_start(
                0
            )
            wrapper.set_margin_end(
                0
            )
            wrapper.set_size_request(
                card_width,
                uniform_height,
            )
            wrapper.set_halign(
                Gtk.Align.START
            )
            wrapper.set_valign(
                Gtk.Align.START
            )
            wrapper.set_hexpand(
                False
            )
            wrapper.set_vexpand(
                False
            )

            card.fixed_width=(
                card_width
            )
            card.fixed_height=(
                uniform_height
            )
            card.set_size_request(
                card_width,
                uniform_height,
            )
            card.set_halign(
                Gtk.Align.FILL
            )
            card.set_hexpand(
                True
            )

        # --------------------------------------------------------
        # INTEGER REMAINDER
        #
        # FlowBox owns the uniform gap. At most slot_count-2 pixels
        # remain after integer division. Add those one at a time to
        # inter-card gaps, repeating identically on every row.
        # --------------------------------------------------------

        layout_entries=(
            visible_entries
            + ghosts
        )

        for index,entry in enumerate(
            layout_entries
        ):
            position=(
                index
                % slot_count
            )

            entry[
                'wrapper'
            ].set_margin_start(
                1
                if (
                    1 <= position <= remainder
                )
                else 0
            )
            entry[
                'wrapper'
            ].set_margin_end(
                0
            )

        # Hidden real cards must never retain a correction from an older
        # visible/filter state.
        for entry in entries:
            if not entry[
                'wrapper'
            ].get_visible():
                entry[
                    'wrapper'
                ].set_margin_start(
                    0
                )
                entry[
                    'wrapper'
                ].set_margin_end(
                    0
                )

        flow.set_size_request(
            usable_width,
            -1,
        )
        flow.set_hexpand(
            False
        )
        flow.set_halign(
            Gtk.Align.START
        )

        for entry in entries:
            entry[
                'picture'
            ].queue_resize()

            overlay=entry.get(
                'overlay'
            )
            if overlay is not None:
                overlay.queue_resize()

            click=entry.get(
                'click'
            )
            if click is not None:
                click.queue_resize()

            entry[
                'widget'
            ].queue_resize()
            entry[
                'wrapper'
            ].queue_resize()

        for ghost in ghosts:
            ghost[
                'widget'
            ].queue_resize()
            ghost[
                'wrapper'
            ].queue_resize()

        flow.queue_resize()
        flow.queue_allocate()

        return False


    def hide_operation_status(self,*_):
        if self.operation_hide_source:
            try:GLib.source_remove(self.operation_hide_source)
            except Exception:pass
            self.operation_hide_source=0
        self.operation_spinner.stop();self.operation_revealer.set_reveal_child(False)
        return False
    def show_activity_line(self,text):
        """The background-activity line; an operation you started keeps the bubble."""
        if self.busy:return False
        if text:self.show_operation_status(text);self.activity_line_shown=True
        elif self.activity_line_shown:self.activity_line_shown=False;self.hide_operation_status()
        return False
    def show_operation_status(self,text,complete=False,icon='object-select-symbolic'):
        self.activity_line_shown=False
        if self.operation_hide_source:
            try:GLib.source_remove(self.operation_hide_source)
            except Exception:pass
            self.operation_hide_source=0
        self.operation_status.set_text(user_messages.friendly_status(text))
        self.operation_revealer.set_reveal_child(True)
        if complete:
            self.operation_spinner.stop();self.operation_spinner.set_visible(False)
            self.operation_icon.set_from_icon_name(icon);self.operation_icon.set_visible(True)
            self.operation_icon.remove_css_class('operation-error')
            if icon=='dialog-warning-symbolic':self.operation_icon.add_css_class('operation-error')
            self.operation_elapsed.set_text('')
            self.operation_dismiss.set_visible(True)
            self.operation_hide_source=GLib.timeout_add(4000,self.hide_operation_status)
        else:
            self.operation_icon.set_visible(False);self.operation_dismiss.set_visible(False)
            self.operation_spinner.set_visible(True);self.operation_spinner.start()
        return False
    # ========================================================
    # GTK COLUMN VIEW — STRUCTURED LIST MODE
    # ========================================================

    def _column_factory(
        self,
        setup,
        bind,
        unbind=None,
    ):
        factory=Gtk.SignalListItemFactory()

        factory.connect(
            'setup',
            setup,
        )

        factory.connect(
            'bind',
            bind,
        )
        factory.connect('bind',lambda *_:GLib.idle_add(lambda:(self._column_sync_selection_widgets(),False)[1]))

        if unbind is not None:
            factory.connect(
                'unbind',
                unbind,
            )

        return factory


    def _column_sorter(self,property_name):
        expression=Gtk.PropertyExpression.new(
            LibraryGameItem,
            None,
            property_name,
        )

        return Gtk.StringSorter.new(
            expression
        )


    def _build_library_column_view(self):
        self.list_name_cells={}
        self.list_action_cells={}

        self.list_store=Gio.ListStore.new(
            LibraryGameItem
        )

        self.list_filter=Gtk.CustomFilter.new(
            self._column_filter_match
        )

        self.list_filter_model=Gtk.FilterListModel.new(
            self.list_store,
            self.list_filter,
        )

        view=Gtk.ColumnView(
            hexpand=True,
            vexpand=True,
        )

        view.add_css_class(
            'library-column-view'
        )
        view.set_halign(
            Gtk.Align.FILL
        )


        view.set_show_column_separators(
            False
        )

        view.set_show_row_separators(
            False
        )

        view.set_single_click_activate(
            False
        )

        # GTK exposes reordering at the whole-view level. We enable it,
        # then enforce Game/Name at index zero after any drag operation.
        view.set_reorderable(
            True
        )

        name_factory=self._column_factory(
            self._column_name_setup,
            self._column_name_bind,
            self._column_name_unbind,
        )

        location_factory=self._column_factory(
            self._column_location_setup,
            self._column_location_bind,
        )

        status_factory=self._column_factory(
            self._column_status_setup,
            self._column_status_bind,
        )

        features_factory=self._column_factory(
            self._column_features_setup,
            self._column_features_bind,
        )

        actions_factory=self._column_factory(
            self._column_actions_setup,
            self._column_actions_bind,
            self._column_actions_unbind,
        )

        specs=(
            # Game owns spare viewport width.
            # Game and Location may be resized.
            # Utility columns use natural content width.
            (
                'Game',
                'name',
                name_factory,
                -1,
                True,
                True,
            ),
            (
                'Location',
                'location',
                location_factory,
                240,
                True,
                False,
            ),
            (
                'Status',
                'status',
                status_factory,
                124,
                False,
                False,
            ),
            (
                'Features',
                'features',
                features_factory,
                132,
                False,
                False,
            ),
            (
                'Actions',
                None,
                actions_factory,
                -1,
                False,
                False,
            ),
        )

        self.list_columns={}

        for (
            title,
            sort_property,
            factory,
            width,
            resizable,
            expand,
        ) in specs:
            column=Gtk.ColumnViewColumn.new(
                title,
                factory,
            )

            column.set_fixed_width(
                width
            )

            column.set_resizable(
                False
            )

            # Game retains its explicit user-controlled width.
            # Fixed right-side columns keep their base width but may
            # absorb spare viewport space instead of bunching left.
            column.set_expand(
                expand
            )

            try:
                column.set_id(
                    title.casefold()
                )
            except Exception:
                pass

            if sort_property is not None:
                column.set_sorter(
                    self._column_sorter(
                        sort_property
                    )
                )

            view.append_column(
                column
            )

            self.list_columns[
                title
            ]=column

        self.list_name_column=self.list_columns[
            'Game'
        ]

        self.list_name_column.connect(
            'notify::fixed-width',
            self._column_name_width_changed,
        )

        self.list_location_column=self.list_columns[
            'Location'
        ]

        self.list_location_column.connect(
            'notify::fixed-width',
            self._column_location_width_changed,
        )

        self._column_width_guard=False
        self._column_location_width_guard=False
        self._column_order_guard=False
        self._column_height_refresh_source=0
        self._column_rows_tall=False

        columns_model=view.get_columns()

        columns_model.connect(
            'items-changed',
            self._column_order_changed,
        )

        self.list_sort_model=Gtk.SortListModel.new(
            self.list_filter_model,
            view.get_sorter(),
        )

        self.list_sort_model.connect('items-changed',lambda *_:GLib.idle_add(self._column_sync_selection_widgets))
        self.list_selection_model=Gtk.NoSelection.new(
            self.list_sort_model
        )

        view.set_model(
            self.list_selection_model
        )

        view.connect(
            'activate',
            self._column_activate,
        )

        return view


    def _column_density_changed(self,*_):
        stage=self.library_stack.get_width()
        if stage>1:self.apply_page_margins(self.page_side_margin(stage))
        width=self.column_scroll.get_hadjustment().get_page_size()
        if width<=1:return
        for title,minimum in (('Location',1060),('Features',860)):
            column=self.list_columns.get(title)
            if column is not None and column.get_visible()!=(width>=minimum):
                column.set_visible(width>=minimum)

    def _column_name_width_changed(self,column,*_):
        width=column.get_fixed_width()
        if 0<=width<420:
            column.set_fixed_width(420)
        # Keep spare viewport space filled while individual columns resize.
        column.set_expand(True)


    def _column_location_width_changed(
        self,
        column,
        *_,
    ):
        if getattr(
            self,
            '_column_location_width_guard',
            False,
        ):
            return

        width=column.get_fixed_width()

        if width<0:
            return

        width=max(160,width)

        if width==column.get_fixed_width():
            return

        self._column_location_width_guard=True

        try:
            column.set_fixed_width(
                width
            )
        finally:
            self._column_location_width_guard=False


    def _column_schedule_height_refresh(self):
        if getattr(
            self,
            '_column_height_refresh_source',
            0,
        ):
            return

        self._column_height_refresh_source=GLib.idle_add(
            self._column_refresh_name_heights
        )


    def _column_refresh_name_heights(self):
        self._column_height_refresh_source=0
        for root in list(self.list_name_cells.values()):
            self._column_update_name_height(root)
        return False


    def _column_name_wraps(
        self,
        root,
        name=None,
    ):
        game=getattr(
            root,
            '_game',
            None,
        )

        if (
            game is None
            and name is None
        ):
            return False

        if name is None:
            name=str(
                game.get(
                    'name',
                    '',
                )
            )

        title_width=root._title.get_width()

        # No real title allocation yet. Wait for the existing
        # notify::width callback instead of guessing.
        if title_width<=1:
            return False

        layout=root._title.create_pango_layout(
            name
        )

        layout.set_width(
            -1
        )

        (
            natural_width,
            _natural_height,
        )=layout.get_pixel_size()

        return (
            natural_width
            > max(
                1,
                title_width,
            )
        )


    def _column_update_name_height(self,root,row_height=None):
        root._title.set_wrap(False)
        root._title.set_single_line_mode(True)
        root._title.set_ellipsize(Pango.EllipsizeMode.END)
        root._title.set_width_chars(18)
        root._title.set_max_width_chars(40)
        root._title.set_size_request(-1,-1)
        root.set_size_request(420,64)


    def _column_order_changed(
        self,
        *_,
    ):
        if getattr(
            self,
            '_column_order_guard',
            False,
        ):
            return

        model=self.column_view.get_columns()

        name_index=None

        for index in range(
            model.get_n_items()
        ):
            if (
                model.get_item(index)
                is self.list_name_column
            ):
                name_index=index
                break

        if (
            name_index is None
            or name_index==0
        ):
            return

        # Right-side columns may move among themselves.
        # Game/Name is permanently pinned at the left edge.
        self._column_order_guard=True

        try:
            self.column_view.remove_column(
                self.list_name_column
            )

            self.column_view.insert_column(
                0,
                self.list_name_column,
            )
        finally:
            self._column_order_guard=False


    def game_matches_view(self,game):
        """The Library's current filter and search, shared by every view."""
        query=self.search.get_text().casefold() if hasattr(self,'search') else ''
        if query and query not in str(game.get('name','')).casefold():return False
        if self.filter=='installed':return bool(game.get('installed'))
        # Windows LibraryScope: Available is what can still be installed.
        if self.filter=='available':return not game.get('blocked') and not game.get('installed')
        return True

    def _column_filter_match(
        self,
        item,
        *_,
    ):
        game=item.game

        query=(
            self.search.get_text().casefold()
            if hasattr(
                self,
                'search'
            )
            else ''
        )

        if (
            query
            and query
            not in str(
                game.get(
                    'name',
                    '',
                )
            ).casefold()
        ):
            return False

        if self.filter=='installed':
            return bool(
                game.get(
                    'installed'
                )
            )

        if self.filter=='available':
            return not game.get('blocked') and not game.get('installed')

        return True


    def _column_reload_store(self):
        while self.list_store.get_n_items():
            self.list_store.remove(
                self.list_store.get_n_items()-1
            )

        for game in self.games:
            self.list_store.append(
                LibraryGameItem(
                    game
                )
            )

        self.list_filter.changed(
            Gtk.FilterChange.DIFFERENT
        )


    def _ensure_game_accent(self,game):
        accent=game.get(
            'accent_class'
        )

        if accent and game.get('_accent_blocked')==bool(game.get('blocked')):
            return accent

        path=accent_source(game)

        if not path:
            return None

        try:
            accent=artwork_accent(
                path,
                self.settings.get(
                    'game_accents',
                    {},
                ).get(
                    game['game']
                ),
                muted=bool(game.get('blocked')),
            )
            game['_accent_blocked']=bool(game.get('blocked'))

            game[
                'accent_class'
            ]=accent

            return accent

        except Exception:
            return None


    def _column_remove_accent(
        self,
        widget,
    ):
        old=getattr(
            widget,
            '_accent_class',
            None,
        )

        if old:
            widget.remove_css_class(
                old
            )

        widget._accent_class=None


    def _column_apply_accent(
        self,
        widget,
        game,
    ):
        self._column_remove_accent(
            widget
        )

        accent=self._ensure_game_accent(
            game
        )

        if accent:
            widget.add_css_class(
                accent
            )

            widget._accent_class=accent


    # ---------------- GAME / NAME ----------------

    def _column_name_setup(
        self,
        _factory,
        list_item,
    ):
        root=Gtk.Box(
            spacing=10,
            valign=Gtk.Align.CENTER,
            hexpand=True,
        )
        root.add_css_class(
            'library-column-cell'
        )
        root.add_css_class(
            'library-column-game'
        )
        root.set_size_request(
            340,
            -1,
        )
        root.set_vexpand(
            False
        )

        check=Gtk.CheckButton(
            valign=Gtk.Align.CENTER,
            halign=Gtk.Align.CENTER,
        )
        check.set_margin_start(
            0
        )
        check.set_margin_end(
            0
        )

        artwork=ListArtwork()

        text=Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=4,
            hexpand=True,
            valign=Gtk.Align.CENTER,
        )
        text.set_vexpand(
            False
        )

        title=label(
            '',
            'card-title',
        )
        title.add_css_class(
            'library-column-title'
        )
        title.set_wrap(
            True
        )
        title.set_wrap_mode(
            Pango.WrapMode.WORD_CHAR
        )
        title.set_lines(
            2
        )
        title.set_single_line_mode(
            False
        )
        title.set_ellipsize(
            Pango.EllipsizeMode.END
        )
        title.set_width_chars(
            8
        )
        title.set_max_width_chars(
            20
        )
        title.set_hexpand(
            True
        )

        meta=LibraryPill(
            kind='source',
        )
        meta.add_css_class(
            'library-source-pill'
        )
        meta.set_wrap(
            False
        )
        meta.set_lines(
            1
        )
        meta.set_single_line_mode(
            True
        )
        meta.set_ellipsize(
            Pango.EllipsizeMode.NONE
        )
        meta.set_width_chars(
            9
        )
        meta.set_max_width_chars(
            9
        )
        meta.set_hexpand(
            False
        )
        meta.set_halign(
            Gtk.Align.START
        )
        meta.set_xalign(
            0.5
        )

        text.append(
            title
        )
        text.append(
            meta
        )

        root.append(
            check
        )
        root.append(
            artwork
        )
        root.append(
            text
        )

        root._check=check
        root._artwork=artwork
        root._title=title
        root._meta=meta
        root._game=None
        root._game_id=None
        root._binding=False
        root._accent_class=None
        root.connect(
            'notify::width',
            lambda *_:self._column_schedule_height_refresh(),
        )

        title.connect(
            'notify::width',
            lambda *_:self._column_schedule_height_refresh(),
        )

        check.connect(
            'toggled',
            self._column_check_toggled,
            root,
        )

        artwork.button.connect(
            'clicked',
            self._column_art_clicked,
            root,
        )

        self.attach_game_context(root,lambda: list_item.get_item().game if list_item.get_item() is not None else None)
        list_item.set_child(
            root
        )


    def _column_bind_name_root(
        self,
        root,
        game,
    ):
        root._game=game
        root._game_id=game[
            'game'
        ]

        root._title.set_text(
            game.get(
                'name',
                '',
            )
        )

        root._meta.set_text(
            str(
                game.get(
                    'source',
                    '',
                )
            ).upper()
        )

        self._column_update_name_height(
            root
        )

        root._check.set_tooltip_text(
            'Select '+game.get(
                'name',
                '',
            )
        )

        path=capsule_art_path(game)

        root._artwork.set_artwork(path)
        root._check.set_sensitive(not bool(game.get('blocked')))
        self.decorate_support_artwork(root._artwork,root._artwork.picture,game,path)

        self._column_apply_accent(
            root,
            game,
        )

        selected=(
            game['game']
            in self.selected_game_ids
        )

        root._binding=True

        try:
            root._check.set_active(
                selected
            )
        finally:
            root._binding=False

        root._artwork.set_selected(
            selected
        )
        self.sync_row_check(root)

    def sync_row_check(self,root):
        """Keep the check visible for games that can be selected."""
        game=root._game or {}
        shown=bool(root._game) and not game.get('blocked')
        root._check.set_opacity(1 if shown else 0)
        root._check.set_can_target(shown)
        root._check.set_focusable(shown)


    def _column_name_bind(
        self,
        _factory,
        list_item,
    ):
        root=list_item.get_child()
        item=list_item.get_item()

        old_id=getattr(
            root,
            '_game_id',
            None,
        )

        if (
            old_id
            and self.list_name_cells.get(
                old_id
            )
            is root
        ):
            self.list_name_cells.pop(
                old_id,
                None,
            )

        game=item.game

        self._column_bind_name_root(
            root,
            game,
        )

        self.list_name_cells[
            game['game']
        ]=root

        self._column_schedule_height_refresh()


    def _column_name_unbind(
        self,
        _factory,
        list_item,
    ):
        root=list_item.get_child()

        game_id=getattr(
            root,
            '_game_id',
            None,
        )

        if (
            game_id
            and self.list_name_cells.get(
                game_id
            )
            is root
        ):
            self.list_name_cells.pop(
                game_id,
                None,
            )

        self._column_remove_accent(
            root
        )

        root._game=None
        root._game_id=None


    def _column_check_toggled(
        self,
        check,
        root,
    ):
        if root._binding:
            return

        game_id=root._game_id

        if not game_id:
            return

        if check.get_active() and root._game and root._game.get('blocked'):
            root._binding=True;check.set_active(False);root._binding=False
            return
        if check.get_active():
            self.selected_game_ids.add(
                game_id
            )
        else:
            self.selected_game_ids.discard(
                game_id
            )

        self._column_sync_selection_widgets()
        self._update_selection_summary()


    def _column_art_clicked(
        self,
        _button,
        root,
    ):
        if root._game is not None:
            self.details(
                root._game
            )


    # ---------------- LOCATION ----------------

    def _column_location_setup(
        self,
        _factory,
        list_item,
    ):
        root=Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=1,
            valign=Gtk.Align.CENTER,
            halign=Gtk.Align.FILL,
            hexpand=True,
        )
        root.add_css_class(
            'library-column-cell'
        )
        root.set_size_request(
            160,
            -1,
        )
        root.set_vexpand(
            False
        )


        source=label(
            '',
            'library-column-primary',
        )

        path=label(
            '',
            'library-list-location',
        )
        path.set_single_line_mode(
            False
        )
        path.set_ellipsize(
            Pango.EllipsizeMode.NONE
        )
        path.set_width_chars(
            1
        )
        path.set_max_width_chars(
            -1
        )

        path.set_wrap(True)
        path.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        root.append(
            source
        )
        root.append(
            path
        )

        root._source=source
        root._path=path

        self.attach_game_context(root,lambda: list_item.get_item().game if list_item.get_item() is not None else None)
        list_item.set_child(
            root
        )


    def _column_location_bind(
        self,
        _factory,
        list_item,
    ):
        root=list_item.get_child()
        game=list_item.get_item().game

        root._source.set_text(
            game.get(
                'source',
                '',
            )
        )

        root._path.set_text(
            game.get(
                'game',
                '',
            )
        )


    # ---------------- STATUS ----------------

    def _column_status_setup(
        self,
        _factory,
        list_item,
    ):
        root=Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=3,
            valign=Gtk.Align.CENTER,
            halign=Gtk.Align.START,
        )
        root.add_css_class(
            'library-column-cell'
        )
        root.add_css_class(
            'library-status-stack'
        )
        root.set_size_request(
            -1,
            -1,
        )
        root.set_vexpand(
            False
        )

        primary=Gtk.Box(
            spacing=LIBRARY_PILL_GAP,
            valign=Gtk.Align.CENTER,
            halign=Gtk.Align.START,
            hexpand=False,
        )
        primary.add_css_class(
            'library-status-line'
        )
        primary.add_css_class(
            'library-status-primary'
        )
        primary.set_size_request(
            LIBRARY_LIST_STATUS_WIDTH,
            LIBRARY_PILL_HEIGHT,
        )

        dot=label(
            '●',
            'library-list-status-dot',
        )
        dot.set_size_request(
            LIBRARY_PILL_ICON_SIZE,
            -1,
        )
        dot.set_margin_start(
            LIBRARY_PILL_HPAD_START
        )
        dot.set_xalign(
            0.5
        )

        state=label(
            '',
            'library-list-status-text',
        )
        state.set_margin_end(
            LIBRARY_PILL_HPAD_END
        )

        primary.append(
            dot
        )
        primary.append(
            state
        )

        test=LibraryPill(
            kind='status',
        )
        test.add_css_class(
            'library-test-pill'
        )
        test.set_halign(
            Gtk.Align.START
        )
        test.set_xalign(
            0.5
        )
        test.set_wrap(
            False
        )
        test.set_lines(
            1
        )
        test.set_single_line_mode(
            True
        )
        test.set_ellipsize(
            Pango.EllipsizeMode.NONE
        )
        test.set_width_chars(
            9
        )
        test.set_max_width_chars(
            9
        )

        test.set_fixed_width(
            LIBRARY_LIST_STATUS_WIDTH
        )
        test.set_size_request(
            LIBRARY_LIST_STATUS_WIDTH,
            -1,
        )

        root.append(
            primary
        )
        root.append(
            test
        )

        root._dot=dot
        root._state=state
        root._test=test
        # Tiny OS mark beside "Installed".
        root._os=Gtk.Image(pixel_size=10,visible=False,valign=Gtk.Align.CENTER)
        root._os.add_css_class('library-pill-os')
        primary.append(root._os)

        self.attach_game_context(root,lambda: list_item.get_item().game if list_item.get_item() is not None else None)
        list_item.set_child(
            root
        )


    def _column_status_bind(
        self,
        _factory,
        list_item,
    ):
        root=list_item.get_child()
        game=list_item.get_item().game

        for css_class in (
            'installed',
            'available',
            'unavailable',
        ):
            root._dot.remove_css_class(
                css_class
            )

        if game.get('blocked'):
            text='Unsupported'
            css='unavailable'
        elif game.get('installed'):
            text='Installed'
            css='installed'
        else:
            text='Available'
            css='available'

        root._dot.add_css_class(
            css
        )

        root._state.set_text(
            text
        )
        installed_on=game.get('installed_on') if game.get('installed') else None
        root._os.set_visible(installed_on in ('linux','windows'))
        if installed_on in ('linux','windows'):
            root._os.set_from_icon_name('rtx-os-'+installed_on+'-symbolic')
            root._os.set_tooltip_text('Installed with rtxForge on '+installed_on.title())

        test_status=library_display_test_status(
            game
        )

        root._test.set_text(
            test_status.upper()
        )
        root._test.set_visible(test_status.casefold() not in ('untested','n/a',''))

        for css_class in (
            'test-untested',
            'test-tested',
        ):
            root._test.remove_css_class(
                css_class
            )

        root._test.add_css_class(
            'test-untested'
            if test_status.casefold()=='untested'
            else 'test-tested'
        )


    # ---------------- FEATURES ----------------

    def _column_features_setup(
        self,
        _factory,
        list_item,
    ):
        root=Gtk.Box(
            spacing=6,
            valign=Gtk.Align.CENTER,
            halign=Gtk.Align.START,
        )
        root.add_css_class(
            'library-column-cell'
        )
        root.set_size_request(
            -1,
            -1,
        )
        root.set_vexpand(
            False
        )


        nr=label(
            '',
            'library-list-chip',
        )

        mfg=label(
            '',
            'library-list-chip',
        )

        for chip in (nr,mfg):
            chip.set_wrap(False);chip.set_single_line_mode(True)
            chip.set_ellipsize(Pango.EllipsizeMode.NONE)
            chip.set_valign(Gtk.Align.CENTER)

        root.append(
            nr
        )
        root.append(
            mfg
        )

        root._nr=nr
        root._mfg=mfg

        self.attach_game_context(root,lambda: list_item.get_item().game if list_item.get_item() is not None else None)
        list_item.set_child(
            root
        )


    def _column_features_bind(
        self,
        _factory,
        list_item,
    ):
        root=list_item.get_child()
        game=list_item.get_item().game

        nr_value=(
            game.get(
                'nr_strength'
            )
            if game.get(
                'nr_strength'
            )
            is not None
            else '—'
        )

        mfg_value=(
            game.get(
                'mfg_multiplier'
            )
            if game.get(
                'mfg_multiplier'
            )
            is not None
            else '—'
        )

        root._nr.set_markup(
            '<span weight="800">NR</span> '
            '<span weight="500">'
            +GLib.markup_escape_text(
                str(nr_value)
            )
            +'</span>'
        )

        root._mfg.set_markup(
            '<span weight="800">MFG</span> '
            '<span weight="500">'
            +GLib.markup_escape_text(
                'Auto' if mfg_value == 'auto' else 'Off' if mfg_value == 0 else str(mfg_value) + ('×' if isinstance(mfg_value,int) else '')
            )
            +'</span>'
        )

        root._nr.remove_css_class(
            'active'
        )
        root._mfg.remove_css_class(
            'active'
        )

        profile=game.get(
            'profile',
            '',
        )

        if profile in (
            'NR Only',
            'NR + MFG',
        ):
            root._nr.add_css_class(
                'active'
            )

        if profile in (
            'MFG Only',
            'NR + MFG',
        ):
            root._mfg.add_css_class(
                'active'
            )


    # ---------------- ACTIONS ----------------

    def _column_actions_setup(
        self,
        _factory,
        list_item,
    ):
        root=Gtk.Box(
            spacing=6,
            halign=Gtk.Align.START,
            valign=Gtk.Align.CENTER,
        )
        root.add_css_class(
            'library-column-cell'
        )
        root.add_css_class(
            'library-column-actions'
        )
        root.set_size_request(
            -1,
            -1,
        )
        root.set_vexpand(
            False
        )

        primary=Gtk.Button(
            label='Install'
        )
        primary.set_size_request(
            88,
            -1,
        )
        primary.set_halign(
            Gtk.Align.START
        )
        primary.set_hexpand(
            False
        )

        more=Gtk.Button(
            icon_name='view-more-symbolic',
        )
        more.set_size_request(
            36,
            -1,
        )
        more.set_halign(
            Gtk.Align.START
        )
        more.set_hexpand(
            False
        )
        more.set_tooltip_text(
            'Game actions'
        )

        root.append(
            primary
        )
        root.append(
            more
        )

        root.set_margin_start(8)
        root.set_margin_end(16)
        root._primary=primary
        root._more=more
        root._game=None
        root._game_id=None
        root._accent_class=None

        primary.connect(
            'clicked',
            self._column_primary_clicked,
            root,
        )

        more.connect(
            'clicked',
            self._column_more_clicked,
            root,
        )

        self.attach_game_context(root,lambda: list_item.get_item().game if list_item.get_item() is not None else None)
        list_item.set_child(
            root
        )


    def _column_bind_actions_root(
        self,
        root,
        game,
    ):
        root._game=game
        root._game_id=game[
            'game'
        ]

        blocked=bool(
            game.get(
                'blocked'
            )
        )

        # Geometry stays constant between Install / Restore / Apply.
        root._primary.set_size_request(
            88,
            -1,
        )
        root._primary.set_halign(
            Gtk.Align.START
        )
        root._primary.set_hexpand(
            False
        )

        caption=self.list_primary_caption(game)
        content=Gtk.Box(spacing=10,halign=Gtk.Align.CENTER,valign=Gtk.Align.CENTER)
        glyph=action_icon(caption)
        image=Gtk.Image.new_from_icon_name(glyph)
        image.set_visible(BUTTON_GLYPHS and glyph is not None)
        if glyph:BUTTON_IMAGES.add(image)
        content.append(image);content.append(label(caption))
        root._primary.set_child(content)
        root._primary.set_tooltip_text(None)
        root._primary.set_size_request(108,-1)

        enabled=(
            not self.busy
            or self.task_kind=='art'
        )

        compatible=bool(
            self.hardware_info
            and self.hardware_info[
                'ready'
            ]
        )

        root._primary.set_sensitive(
            enabled and self.list_primary_enabled(game,compatible)
        )

        root._more.set_sensitive(
            enabled
        )

        self._column_apply_accent(
            root,
            game,
        )

        if (
            game['game']
            in self.selected_game_ids
        ):
            root.add_css_class(
                'selected-actions'
            )
        else:
            root.remove_css_class(
                'selected-actions'
            )


    def _column_actions_bind(
        self,
        _factory,
        list_item,
    ):
        root=list_item.get_child()

        old_id=getattr(
            root,
            '_game_id',
            None,
        )

        if (
            old_id
            and self.list_action_cells.get(
                old_id
            )
            is root
        ):
            self.list_action_cells.pop(
                old_id,
                None,
            )

        game=list_item.get_item().game

        self._column_bind_actions_root(
            root,
            game,
        )

        self.list_action_cells[
            game['game']
        ]=root


    def _column_actions_unbind(
        self,
        _factory,
        list_item,
    ):
        root=list_item.get_child()

        game_id=getattr(
            root,
            '_game_id',
            None,
        )

        if (
            game_id
            and self.list_action_cells.get(
                game_id
            )
            is root
        ):
            self.list_action_cells.pop(
                game_id,
                None,
            )

        self._column_remove_accent(
            root
        )

        root._game=None
        root._game_id=None


    def _column_primary_clicked(
        self,
        _button,
        root,
    ):
        game=root._game

        if game is None or game.get('blocked'):return
        if getattr(self,'preset_selecting',False):
            self.apply_presets_to([game])
        elif game.get('installed') and not self.needs_linux_setup(game):
            self.launch_action('uninstall',targets=[game])
        else:
            self.launch_action('install',targets=[game])

    def needs_linux_setup(self,game):
        """Installed with rtxForge on Windows, not yet set up (adapted) to run under Proton."""
        return game.get('installed_on')=='windows' and bool(game.get('adaptable') or not game.get('linux_ready'))

    def game_feature_action(self,game):
        if self.needs_linux_setup(game):
            return action_labels.ADAPT,'install'
        if game.get('installed') and game.get('installed_on')!='windows':
            return action_labels.UPDATE,'update'
        return action_labels.INSTALL,'install'

    def pending_linux_setup(self):
        """Every game installed with rtxForge on Windows that still needs Linux setup, whatever the filter."""
        return [game for game in self.games if not game.get('blocked') and self.needs_linux_setup(game)]

    def list_primary_caption(self,game):
        if getattr(self,'preset_selecting',False):return 'Apply'
        if self.needs_linux_setup(game):return 'Adapt'
        return 'Restore' if game.get('installed') else 'Install'

    def list_primary_enabled(self,game,compatible):
        if game.get('blocked'):return False
        if getattr(self,'preset_selecting',False):return bool(game.get('installed'))
        return bool(game.get('installed') or compatible)

    def attach_game_context(self,widget,get_game):
        gesture=Gtk.GestureClick(button=3)
        def pressed(controller,_count,x,y):
            game=get_game()
            if game is not None:
                controller.set_state(Gtk.EventSequenceState.CLAIMED)
                self.game_context_menu(widget,game,x,y)
        gesture.connect('pressed',pressed)
        widget.add_controller(gesture)

    def game_context_menu(self,widget,game,x=None,y=None):
        pop=Gtk.Popover()
        pop.set_parent(widget)
        if x is not None:
            rect=Gdk.Rectangle();rect.x=int(x);rect.y=int(y);rect.width=1;rect.height=1
            pop.set_pointing_to(rect)
        content=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=4)
        margins(content,6)
        def add(caption,callback,enabled=True):
            action=button(caption,lambda *_:(pop.popdown(),callback()))
            action.add_css_class('flat');action.set_sensitive(enabled)
            action.get_child().set_halign(Gtk.Align.START)
            content.append(action)
        add('Game Details',lambda:self.details(game))
        def files():
            self.details(game);self.detail_pages.set_visible_child_name('DLSS Files')
        add('DLSS Files',files)
        if game.get('installed_on')=='windows' and not game.get('adaptable'):
            # Older Windows record without shared state: Linux only adds or removes its Proton setting.
            if self.needs_linux_setup(game):add(action_labels.ADAPT,lambda:self.launch_action('install',targets=[game]),not self.busy)
            else:add(action_labels.REMOVE_ADAPT,lambda:self.launch_action('uninstall',targets=[game]),not self.busy)
        else:
            # A Windows install with shared state is adapted for Linux (Set Up) or restored right here.
            feature_label,feature_op=self.game_feature_action(game)
            add(feature_label,lambda:self.launch_action(feature_op,targets=[game]),(feature_op=='update' or not game.get('blocked')) and not self.busy)
            add('Restore Original Files',lambda:self.launch_action('uninstall',targets=[game]),bool(game.get('installed')) and not self.busy)
        add('Open Folder',lambda:Gio.AppInfo.launch_default_for_uri(Path(game['game']).as_uri(),None),not self.options.demo)
        if self.adoptable(game):add('Adopt Existing Setup…',lambda:self.choose_adoption([game]),not self.busy)
        add('Remove from Library',lambda:self.confirm_remove_game(game),not self.busy)
        pop.set_child(content)
        pop.connect('closed',lambda *_:GLib.idle_add(lambda:(pop.unparent(),False)[1]))
        pop.popup()
        return pop

    def prepare_scope(self,rows,targets=None):
        """The reviewed scope, for engines that check it ({} for older services)."""
        import inspect
        try:accepts='scope' in inspect.signature(self.service.prepare).parameters
        except (TypeError,ValueError):accepts=False
        if not accepts:return {}
        kind='selected' if self.selected_game_ids or (targets is not None and len(rows)==1) else 'filtered'
        return {'scope':{'kind':kind,'games':[row['game'] for row in rows]}}

    @staticmethod
    def runtime_api():
        """Linux runtime helpers (Global, game menus, App Storage), when this build has them."""
        try:
            import linux_runtime
            return linux_runtime
        except ImportError:
            return None

    def adoptable(self,game):
        # Anti-cheat titles with a verified offline-only route adopt through that reviewed exception, as on Windows.
        offline=game.get('blocked')=='Anti-cheat detected' and game.get('offline_available')
        return bool(game.get('adoption_available')) and (not game.get('blocked') or bool(offline))

    def choose_adoption(self,games):
        """Adopt keeps the detected files and tuning; Adopt and Reinstall puts in a fresh copy. Both can be restored to before Adoption."""
        games=[g for g in games if self.adoptable(g)]
        if not games:
            self.toast('No detected setups to adopt.');return
        names=games[0]['name'] if len(games)==1 else f'{len(games)} games'
        dialog=Adw.AlertDialog(heading='Adopt the existing setup in '+names+'?',
                               body='rtxForge found NR or MFG files it didn\u2019t install. Adopt keeps those files and their tuning and starts managing them. '
                                    'Adopt and Reinstall backs them up and installs a clean copy. Either way, Restore returns to the setup from before Adoption.')
        dialog.add_response('cancel','Cancel');dialog.add_response('adopt-clean','Adopt and Reinstall');dialog.add_response('adopt','Adopt')
        dialog.set_response_appearance('adopt',Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response('adopt');dialog.set_close_response('cancel')
        dialog.connect('response',lambda _d,response:self.adopt_games(games,response) if response in ('adopt','adopt-clean') else None)
        dialog.present(self)

    def adopt_games(self,games,operation):
        scope=self.prepare_scope(games,games)
        def prepare():
            review=self.service.prepare(games,self.mode,operation,**scope)
            for row in review.get('rows',[]):row.setdefault('detail',row.get('summary',''))
            return review
        flow=self.review_write(operation,prepare=prepare,run=lambda review:self.service.execute(review),
                               details=['Adopt','Keeps current files and tuning' if operation=='adopt' else 'Backs up, then installs a clean copy','Restore returns to before Adoption'],
                               done=lambda _:'Adoption finished. Restore now returns to the setup from before Adoption.')
        if flow is not None:flow.rescan=True

    def apply_color_theme(self):
        global THEME_MODE
        THEME_MODE=self.settings.get('theme') or 'night'
        dark=THEME_MODE!='light'
        self.settings['dark']=dark
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK if dark else Adw.ColorScheme.FORCE_LIGHT)
        apply_neutral_palette()

    def global_review(self,nr,mfg):
        """One-time reviewed NR/MFG change for installed games; never a lasting override."""
        runtime=self.runtime_api()
        params={k:v for k,v in (('nr',nr),('mfg',mfg)) if v is not None}
        if runtime is None or not params:
            self.toast('Choose an NR or MFG change first.' if runtime else 'This build can\u2019t review library-wide changes yet.');return
        self.bulk_review('global',lambda e:runtime.global_review(e,params),runtime.apply_review,
                         ['Apply once','Each game changes once; new installs keep your presets'])

    def menus_review(self):
        runtime=self.runtime_api()
        if runtime is None:
            self.toast('This build can\u2019t update installed games\u2019 menus yet.');return
        params={k:self.settings.get(k,library_media.DEFAULTS[k]) for k in ('optiscaler_ui','optiscaler_intro','reshade_ui','reshade_intro','optiscaler_hotkey')}
        self.bulk_review('menus',lambda e:runtime.menus_review(e,params),runtime.apply_review,
                         ['Apply','Game settings files only','NR, MFG and effects stay on'])

    def overlay_packages_review(self,game=None):
        runtime=self.runtime_api()
        if runtime is None or self.options.demo:
            self.toast('Overlay updates are unavailable in this preview.');return
        import copy,overlay_settings
        params=overlay_settings.options(self.settings)
        params['game_overlay_settings']=copy.deepcopy(self.settings.get('game_overlay_settings',{}))
        if game is not None:params['target_games']=[game['game']]
        self.bulk_review('update-overlays',lambda e:runtime.overlay_packages_review(e,params),runtime.apply_review,
                         ['Update Overlays','Review packages, menus and welcome choices','Original backups and feature tuning are preserved'])

    def bulk_review(self,operation,prepare_raw,apply,details):
        """Shared Checking → Review → Apply for the reviewed bulk changes (plans, blocked, skipped)."""
        import engine_bridge
        raw={}
        def prepare():
            raw['review']=prepare_raw(engine_bridge.module(self.service.config))
            review=raw['review']
            return {'operation':operation,'kind':operation,
                    'rows':[{'name':p['name'],'game':p.get('game'),'summary':p.get('summary',''),
                             'detail':p.get('note',p.get('summary',''))} for p in review.get('plans',[])],
                    'blocked':[{'name':b.get('title',''),'reason':b.get('detail','')} for b in review.get('blocked',[])],
                    'skipped':review.get('skipped',[])}
        def run(_shown):
            result=apply(raw['review'])
            return result.get('message','Done.') if isinstance(result,dict) else str(result)
        flow=self.review_write(operation,prepare=prepare,run=run,details=details)
        if flow is not None:flow.rescan=True

    def storage_roots(self):
        import engine_bridge,storage
        return storage.storage(self.service.config),engine_bridge.module(self.service.config).STATE_ROOT

    def review_storage(self):
        runtime=self.runtime_api()
        if runtime is None:
            self.toast('This build can\u2019t clean up app storage yet.');return
        raw={}
        def prepare():
            app_root,engine_root=self.storage_roots()
            plan=runtime.storage_review(app_root,engine_root);raw['plan']=plan
            rows=[{'name':c.get('title',c.get('key','')),'detail':_size_label(c.get('cleanable_bytes',0))+' unused'}
                  for c in plan.get('categories',[]) if c.get('cleanable_bytes')]
            return {'operation':'storage','kind':'storage','rows':rows,'blocked':[]}
        def run(_shown):
            app_root,engine_root=self.storage_roots()
            return runtime.storage_cleanup(app_root,engine_root,raw['plan'])['message']
        self.review_write('storage',prepare=prepare,run=run,details=['Clear','Unused downloads only','Restore backups and settings are kept'])

    def confirm_remove_games(self,games):
        games=[g for g in games if g]
        if not games:
            self.toast('Select games to remove from the library.');return
        if len(games)==1:return self.confirm_remove_game(games[0])
        body=('Their game files stay where they are, and Rescan won\u2019t bring them back. '
              'Restore them any time from Removed games.')
        dialog=Adw.AlertDialog(heading=f'Remove {len(games)} games from the library?',body=body)
        dialog.add_response('cancel','Cancel');dialog.add_response('remove','Remove')
        dialog.set_response_appearance('remove',Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response('cancel');dialog.set_close_response('cancel')
        def chosen(_dialog,response):
            if response!='remove':return
            removed=list(self.settings.get('removed_games') or [])
            for game in games:
                if game['game'] not in removed:removed.append(game['game'])
                self.selected_game_ids.discard(game['game'])
            self.settings['removed_games']=removed
            if not self.options.demo:library_media.save_settings(self.service.config,self.settings)
            self.show_games(self.games,art=False)
            self.toast(f'{len(games)} games removed from the library.')
        dialog.connect('response',chosen)
        dialog.present(self)

    def show_removed_games(self):
        removed=list(self.settings.get('removed_games') or [])
        if not removed:
            self.toast('No games have been removed.');return
        body='\n'.join(Path(p).name for p in removed[:12])+('\n\u2026' if len(removed)>12 else '')
        dialog=Adw.AlertDialog(heading=f'{len(removed)} removed game'+('s' if len(removed)!=1 else ''),body=body)
        dialog.add_response('close','Close');dialog.add_response('restore','Restore All')
        dialog.set_response_appearance('restore',Adw.ResponseAppearance.SUGGESTED)
        dialog.connect('response',lambda _d,r:self.restore_removed_games() if r=='restore' else None)
        dialog.present(self)

    def confirm_remove_game(self,game):
        """Hide a game from the library without touching its files or rtxForge setup."""
        body=('Its game files stay where they are, and Rescan won\u2019t bring it back. '
              'Restore it any time from Settings \u203a Library.')
        if game.get('installed'):
            body+=' rtxForge features stay installed; restore original files first if you want them gone.'
        dialog=Adw.AlertDialog(heading='Remove '+game['name']+' from the library?',body=body)
        dialog.add_response('cancel','Cancel');dialog.add_response('remove','Remove')
        dialog.set_response_appearance('remove',Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response('cancel');dialog.set_close_response('cancel')
        def chosen(_dialog,response):
            if response!='remove':return
            removed=list(self.settings.get('removed_games') or [])
            if game['game'] not in removed:removed.append(game['game'])
            self.settings['removed_games']=removed
            self.selected_game_ids.discard(game['game'])
            if not self.options.demo:library_media.save_settings(self.service.config,self.settings)
            self.show_games(self.games,art=False)
            self.toast(game['name']+' removed from the library.')
        dialog.connect('response',chosen)
        dialog.present(self)

    def restore_removed_games(self,*_):
        self.settings['removed_games']=[]
        if not self.options.demo:library_media.save_settings(self.service.config,self.settings)
        self.toast('Removed games will return on the next scan.')
        self.scan()

    def _column_more_clicked(self,button,root):
        if root._game is not None:
            self.game_context_menu(button,root._game)


    def _column_activate(
        self,
        _view,
        position,
    ):
        item=self.list_selection_model.get_item(
            position
        )

        if item is not None:
            self.details(
                item.game
            )


    # ---------------- SHARED SELECTION ----------------

    def _style_column_row(self,root,selected):
        widget=root.get_parent()
        while widget is not None and widget.get_css_name()!='row':
            widget=widget.get_parent()
        if widget is None:return
        for name in widget.get_css_classes():
            if name.startswith('art-'):widget.remove_css_class(name)
        for name in root.get_css_classes():
            if name.startswith('art-'):widget.add_css_class(name)
        (widget.add_css_class if selected else widget.remove_css_class)('game-selected')
        count=self.list_sort_model.get_n_items()
        game_id=getattr(root,'_game_id',None)
        for css,index in (('joined-first',0),('joined-last',count-1)):
            edge=count>0 and game_id==self.list_sort_model.get_item(index).game['game']
            (widget.add_css_class if edge else widget.remove_css_class)(css)

    def _column_sync_selection_widgets(self):
        for game_id,root in list(
            self.list_name_cells.items()
        ):
            selected=(
                game_id
                in self.selected_game_ids
            )

            self._style_column_row(root,selected)
            root._binding=True

            try:
                if (
                    root._check.get_active()
                    != selected
                ):
                    root._check.set_active(
                        selected
                    )
            finally:
                root._binding=False

            root._artwork.set_selected(
                selected
            )
            self.sync_row_check(root)

        for game_id,root in list(
            self.list_action_cells.items()
        ):
            if (
                game_id
                in self.selected_game_ids
            ):
                root.add_css_class(
                    'selected-actions'
                )
            else:
                root.remove_css_class(
                    'selected-actions'
                )


    def library_art_scale(self):
        """Artwork size in percent (75–150), 100 until the person changes it."""
        if not self.settings.get('art_scale_chosen'):return 100
        try:value=int(self.settings.get('art_scale',100))
        except (TypeError,ValueError):value=100
        return max(75,min(150,value))

    def art_scale_changed(self,scale):
        value=int(round(scale.get_value()/5)*5)
        if value==self.library_art_scale() and self.settings.get('art_scale_chosen'):return
        self.settings['art_scale']=value;self.settings['art_scale_chosen']=True
        self.update_library_spacing()
        if not self.options.demo:
            if getattr(self,'_art_scale_save',0):GLib.source_remove(self._art_scale_save)
            def save():
                self._art_scale_save=0
                library_media.save_settings(self.service.config,self.settings)
                return False
            self._art_scale_save=GLib.timeout_add(400,save)

    def library_columns_changed(self,widget):
        self.settings['library_columns']=widget.get_value_as_int()
        if not self.options.demo:
            library_media.save_settings(self.service.config,self.settings)
        self.update_library_spacing()

    def _update_selection_summary(self):
        count=len(
            self.selected_game_ids
        )
        if hasattr(self,'reset_all') and not self.defaults_changed():
            self.reset_all.text_label.set_text('Reset')
        # Every targeted game installed with rtxForge on Windows: Install adapts them, Restore removes that.
        pool=self.selected_games() if count else self.games
        adapt=bool(pool) and all(game.get('installed_on')=='windows' for game in pool)
        pending=0 if count else len(self.pending_linux_setup())
        scope=pool if count else [game for game in pool if self.game_matches_view(game)]
        update=self.library_feature_update(scope)
        for name in ('install_all','sticky_install_all'):
            widget=getattr(self,name,None)
            if widget:widget.set_label(action_labels.library(count,adapt,pending,update=update)[0])
        for name in ('uninstall_all','sticky_remove_all'):
            widget=getattr(self,name,None)
            if widget:widget.set_label(action_labels.library(count,adapt)[1])
        # Icon-only at narrow widths: the tooltip names the action and its scope.
        if hasattr(self,'sticky_install_all'):
            self.sticky_install_all.set_tooltip_text(self.sticky_install_all.get_label()+(' · selected games' if count else ' · whole library'))
            self.sticky_remove_all.set_tooltip_text(self.sticky_remove_all.get_label()+(' · selected games' if count else ' · whole library'))
        toggle=getattr(self,'select_toggle',None)
        if toggle:
            toggle.set_label('Clear' if count else 'Select all')
            toggle.set_tooltip_text('Clear selection' if count else 'Select every game in this view')
        self.sync_preset_bar()


        if hasattr(
            self,
            'selected_label'
        ):
            self.selected_label.set_text(
                f'{count} selected'
                +(
                    ' · across the whole library'
                    if count
                    else ''
                )
            )

        if hasattr(
            self,
            'install_all'
        ):
            self.controls()


    def _column_refresh_game(self,game):
        game_id=game.get(
            'game'
        )

        root=self.list_name_cells.get(
            game_id
        )

        if root is not None:
            self._column_bind_name_root(
                root,
                game,
            )

        action_root=self.list_action_cells.get(
            game_id
        )

        if action_root is not None:
            self._column_bind_actions_root(
                action_root,
                game,
            )


    def view_changed(self,toggle,key,force=False):
        if (
            not toggle.get_active()
            or (not force and self.settings.get(
                'library_view'
            )==key)
        ):
            return

        self._switching_library_view=True
        self.library_scroll.get_vadjustment().set_value(0)
        self.column_scroll.get_vadjustment().set_value(0)
        self.settings['library_view']=key
        # Artwork size applies to posters and capsules, not the list.
        if hasattr(self,'art_scale'):self.art_scale.set_sensitive(key!='list')

        if key=='list':
            self._column_reload_store()
            self.library_stack.set_visible_child_name('list')
        elif self.cards:
            for entry in self.cards.values():self.paint_card(entry)
            self.library_stack.set_visible_child_name('gallery')
            self.update_library_spacing()
            self.filter_games()
        else:
            self.show_games(self.games,False)

        def settle_view():
            self.library_scroll.get_vadjustment().set_value(0)
            self.column_scroll.get_vadjustment().set_value(0)
            self._switching_library_view=False
            self._collapse_library_header(self.library_scroll.get_vadjustment())
            return False
        GLib.idle_add(settle_view)

        if not self.options.demo:
            library_media.save_settings(self.service.config,self.settings)

    def update_library_dlss(self,*_,games=None):
        self.update_dlss_games(list(self.games if games is None else games))

    def selected_or_library(self):
        """Library-wide actions act on the selection, else the current view."""
        try:return operation_targets(self.games,self.selected_game_ids,self.game_matches_view)
        except ScopeError as error:
            self.toast(str(error));return []

    def library_feature_update(self, games):
        return any(self.game_feature_action(game)[1]=='update' for game in games) and (
            bool(self.selected_game_ids) or all(game.get('installed') for game in games))

    def launch_scoped(self,operation,**kwargs):
        """Toolbar actions: never widen past the selection or current view."""
        if operation=='install' and not self.selected_game_ids:
            # "Adapt to Linux (N)": the Windows installs still needing setup, wherever the filter is.
            pending=self.pending_linux_setup()
            if pending:
                self.launch_action('install',False,targets=pending,**kwargs);return
        targets=self.selected_or_library()
        if not targets:return
        if operation=='install' and self.library_feature_update(targets):
            operation='update'
        elif operation=='install':
            targets=[game for game in targets if self.game_feature_action(game)[1]!='update']
        self.launch_action(operation,not bool(self.selected_game_ids),targets=targets,**kwargs)

    def update_dlss_games(self,games):
        """Review DLSS Update → Updating → Done, in one dialog."""
        if self.busy and self.task_kind!='art':return
        targets=list({game['game']:game for game in games if not game.get('blocked')}.values())
        if not targets:
            self.toast('No games selected.');return
        self.operation_games=targets
        self.operation_cancel=None
        flow=self.new_operation_flow('update-dlss',targets)
        review={'operation':'update-dlss','rows':[{'name':game['name'],'game':game['game'],'detail':'Check for newer DLSS files'} for game in targets],'blocked':[]}
        details=['Update','Only older supported native DLSS files are updated','Previous copies are backed up']
        def run(_review):
            if self.options.demo:return
            import runtime_updates
            flow.show_progress(len(targets));flow.rescan=True
            flow.cancel_button.set_sensitive(False)
            def finished(result):
                message=str(result['updated_games'])+(' game updated.' if result['updated_games']==1 else ' games updated.')
                if result['skipped']:message+=' '+str(len(result['skipped']))+' games skipped; see Activity.'
                self.log.extend(result['skipped'])
                self.finish_progress(True,message)
            self.start('Update DLSS Files',lambda:runtime_updates.manage(self.service.config,targets),finished)
        flow.show_review(review,run,details,enabled=not self.options.demo)

    def manage_dlss_files(self,game,restore=False,replace_same=False,_reviewed=False):
        if restore and not _reviewed:
            review={'operation':'restore-dlss','rows':[{'name':game['name'],'game':game['game'],'detail':'Put back the DLSS files this game shipped with. rtxForge’s backups are used.'}],'blocked':[]}
            def run(_review):
                import runtime_updates
                return runtime_updates.restore_game(self.service.config,game['game'])
            self.review_write('restore-dlss',review,run=run,details=['Restore','Original DLSS files'],done=lambda _:'Original DLSS files restored.')
            return
        if self.options.demo:
            self.toast('Preview mode · game writes disabled')
            return
        import runtime_updates
        work=(lambda:runtime_updates.restore_game(self.service.config,game['game'])) if restore else (lambda:runtime_updates.manage(self.service.config,[game],replace_same=replace_same))
        def finished(result):
            if restore:
                self.toast('Original DLSS files restored')
            elif result['skipped']:
                self.toast(result['skipped'][0])
            else:
                self.toast('DLSS files updated' if result['updated_games'] else 'No DLSS updates needed')
            if self.detail_game==game['game'] and self.dialog is self.detail_dialog:
                self.details(game)
                self.detail_pages.set_visible_child_name('DLSS Files')
        self.start('DLSS Files',work,finished)

    def toast(self,text):self.overlay.add_toast(Adw.Toast.new(str(text)))
    def profile_changed(self,group,*_):
        self.mode=group.get_active_name() or 'mfg-only'
        self.profile_note.set_text({'nr-only':'Neural Rendering','nr-mfg':'Neural Rendering and frame generation','mfg-only':'Native frame generation'}[self.mode])
    def tuning_controls(self,initial,installation=False):
        outer=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=16)
        box=Gtk.Box(spacing=16)
        outer.append(box)
        widgets={}

        for key,title,upper in [
            ('nr_strength','NR Strength',2.0),
            ('sharpening_strength','Sharpening',1.0),
        ]:
            pod=Gtk.Box(hexpand=True)
            pod.add_css_class('control-pod')
            box.append(pod)

            group=Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=3,
                hexpand=True,
                valign=Gtk.Align.CENTER,
            )
            pod.append(group)

            raw=initial.get(key)
            if raw is None:
                raw=self.settings.get(
                    key,
                    2.0 if key=='nr_strength' else 0.5,
                )

            # Backward-compatible display for old preset-shaped rows.
            if isinstance(raw,str):
                if raw=='off':
                    value=0.0
                else:
                    preset=self.strength_presets.get(raw,{})
                    field='nr' if key=='nr_strength' else 'sharpness'
                    try:value=float(preset[field])
                    except (KeyError,TypeError,ValueError):
                        value=2.0 if key=='nr_strength' else 0.5
            else:
                try:value=float(raw)
                except (TypeError,ValueError):
                    value=2.0 if key=='nr_strength' else 0.5

            value=max(0.0,min(upper,round(value,1)))

            adjustment=Gtk.Adjustment(
                value=value,
                lower=0.0,
                upper=upper,
                step_increment=0.1,
                page_increment=0.1,
            )

            header=Gtk.Box(spacing=8)
            heading=label(title,'heading')
            heading.set_wrap(False)
            heading.set_hexpand(True)
            header.append(heading)

            spin=Gtk.SpinButton.new(
                adjustment,
                0.1,
                1,
            )
            spin.set_numeric(True)
            spin.add_css_class(
                'tuning-number-input'
            )
            spin.set_width_chars(4)
            spin.set_valign(Gtk.Align.CENTER)
            spin.update_property(
                [Gtk.AccessibleProperty.LABEL],
                [title+' exact value'],
            )
            header.append(spin)

            group.append(header)

            slider=Gtk.Scale(
                orientation=Gtk.Orientation.HORIZONTAL,
                adjustment=adjustment,
            )
            slider.set_digits(1)
            slider.set_draw_value(False)
            slider.set_hexpand(True)
            slider.set_size_request(125,-1)
            slider.update_property(
                [Gtk.AccessibleProperty.LABEL],
                [title],
            )

            slider.set_tooltip_text(
                '0.0 - 2.0 · 0.1 increments'
                if key=='nr_strength'
                else '0.0 - 1.0 · 0.1 increments'
            )

            # Existing code changes slider sensitivity. Keep the numeric
            # entry synchronized with that state too.
            slider.connect(
                'notify::sensitive',
                lambda w,*_,sp=spin:
                    sp.set_sensitive(w.get_sensitive()),
            )

            group.append(slider)

            detail=label('','dim-label')
            group.append(detail)

            def update(w,d=detail,k=key):
                number=round(w.get_value(),1)
                if number==0.0:
                    d.set_text('Disabled')
                elif k=='nr_strength':
                    d.set_text(
                        f'Intensity / skin · {number:.1f}'
                    )
                else:
                    d.set_text(
                        f'Sharpness · {number:.1f}'
                    )

            slider.connect('value-changed',update)
            update(slider)

            widgets[key]=slider

        pod=Gtk.Box()
        pod.add_css_class('control-pod')
        outer.append(pod)
        source=dict(self.settings)
        source.update({k:v for k,v in initial.items() if k in ('mfg_multiplier','dynamic_mfg','mfg_saved_mode','mfg_saved_multiplier') and v is not None})
        # A scan row (has 'game') decides for itself; the Presets page and multi-game
        # reviews use the library rule (Windows Settings.DynamicMfgSupported).
        game=initial if 'game' in initial else None
        legacy=initial.get('runtime_provider',self.settings.get('runtime_provider'))!='skynizz'
        dynamic=mfg_choice.dynamic_supported(self.settings,game) and not legacy
        multiplier=MfgControl(source,dynamic_available=dynamic,dynamic_reason=mfg_choice.dynamic_reason(dynamic,game))
        pod.append(multiplier)
        widgets['mfg_multiplier']=multiplier

        values=initial.get('feature_controls',self.settings.get('feature_controls',{})) or {}
        if not values or legacy:
            values={**values,'intensity':widgets['nr_strength'].get_value(),
                    'sharpness':widgets['sharpening_strength'].get_value(),
                    'enabled':int(bool(initial.get('nr_on_launch',self.settings.get('nr_on_launch',False))))}
        features=FeaturePresets(values,advanced=self.settings.get('overlay_controls')=='classic',
                                mode=initial.get('feature_mode',self.mode),legacy=legacy,installation=installation)
        if installation:
            # Windows installation view: MFG and the three primary NR fields,
            # followed by the collapsed secondary settings disclosure.
            outer.remove(pod)
            primary=features.get_first_child()
            features.remove(primary)
            nr=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,hexpand=True)
            nr.add_css_class('control-pod');nr.append(primary)
            nr.set_valign(Gtk.Align.START);pod.set_valign(Gtk.Align.START)
            pod.set_hexpand(True)
            columns=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=24,homogeneous=True)
            columns.append(pod);columns.append(nr)
            outer.append(columns)
            def fit_columns(widget,_clock):
                direction=Gtk.Orientation.HORIZONTAL if widget.get_width()>=640 else Gtk.Orientation.VERTICAL
                if widget.get_orientation()!=direction:widget.set_orientation(direction)
                widget.set_homogeneous(direction==Gtk.Orientation.HORIZONTAL)
                return True
            columns.add_tick_callback(fit_columns)
        outer.append(features)
        box.set_visible(False)
        def sync_legacy(*_):
            values=features.get_value()
            widgets['nr_strength'].set_value(values['intensity'])
            widgets['sharpening_strength'].set_value(values['sharpness'])
        features.connect('value-changed',sync_legacy)
        for old,key in (('nr_strength','intensity'),('sharpening_strength','sharpness')):
            widgets[old].connect('value-changed',lambda slider,k=key:features.inputs[k][1].set_value(slider.get_value()))
        widgets['feature_controls']=features
        return outer,widgets

    def tuning_values(self,widgets):
        values={}
        for key,w in widgets.items():
            if key=='feature_controls':
                if not w.legacy:values[key]=w.get_value()
            elif key=='mfg_multiplier':values.update(w.values())
            else:values[key]=round(float(w.get_value()),1)
        return values

    def overview_facts(self,game):
        """Windows GamePage Overview: notices, glyph fact rows in columns, then the game folder."""
        box=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=12)
        def fact_row(title,value,icon,suffix=None):
            listing=Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE,valign=Gtk.Align.START)
            listing.add_css_class('boxed-list');listing.add_css_class('overview-fact-card')
            row=Adw.ActionRow(title=title,subtitle=str(value),subtitle_selectable=True)
            image=Gtk.Image(icon_name=icon,pixel_size=20);image.add_css_class('overview-fact-icon')
            row.add_prefix(image)
            if suffix is not None:row.add_suffix(suffix)
            listing.append(row)
            return listing
        if game.get('offline_only'):
            offline=Adw.PreferencesGroup(title='Offline-only features',description=overview_facts.LINUX_OFFLINE_NOTE)
            box.append(offline)
        if self.adoptable(game):
            review=button('Review Adoption',lambda *_:self.choose_adoption([game]));review.set_valign(Gtk.Align.CENTER)
            box.append(fact_row('Adoption available',overview_facts.ADOPTION_NOTE,'emblem-important-symbolic',review))
        if not game.get('blocked') and game.get('installed') and game.get('installed_on')=='windows':
            banner=Adw.Banner(title=overview_facts.WINDOWS_NOTE,revealed=True)
            banner.add_css_class('overview-banner');box.append(banner)
        glyphs={'Features':'computer-symbolic','Compatibility':'emblem-ok-symbolic',
                'Neural rendering':'rtx-sparkle-symbolic','Multi-Frame Generation':'video-display-symbolic'}
        import compat_list
        overview_game=dict(game,compat=compat_list.verdict(game))
        facts=[(card['title'],' · '.join(card['values']),glyphs[card['title']])
               for card in overview_summary.cards(overview_game)]
        if facts:
            flow=Gtk.Grid(column_spacing=12,row_spacing=12,column_homogeneous=True,hexpand=True,valign=Gtk.Align.START)
            flow.add_css_class('overview-facts')
            cards=[]
            for title,value,icon in facts:
                card=fact_row(title,value,icon);card.set_size_request(280,-1)
                card.set_hexpand(True);cards.append(card)
            layout={'columns':0}
            def arrange_facts(widget,_clock):
                count=min(len(cards),max(1,(widget.get_width()+12)//292))
                if len(cards)==4 and count==3:count=2
                if count!=layout['columns']:
                    layout['columns']=count
                    for card in cards:
                        if card.get_parent() is widget:widget.remove(card)
                    for index,card in enumerate(cards):
                        alone=index==len(cards)-1 and index%count==0
                        widget.attach(card,index%count,index//count,count if alone else 1,1)
                return True
            flow.add_tick_callback(arrange_facts)
            box.append(flow)
        if not self.options.demo and game.get('exe'):
            extras_box=Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            box.append(extras_box)
            def apply_overview(result):
                if box.get_root() is None:
                    return False
                for widget, card in zip(cards, result['cards']):
                    widget.get_row_at_index(0).set_subtitle(' · '.join(card['values']))
                if result['extras']:
                    extras_box.append(fact_row('Extras',' · '.join(result['extras']),'applications-graphics-symbolic'))
                return False
            def inspect_overview():
                try:
                    import engine_bridge
                    result=overview_summary.inspect(overview_game,engine_bridge.module(self.service.config))
                except (OSError, ValueError):
                    return
                GLib.idle_add(apply_overview,result)
            threading.Thread(target=inspect_overview,daemon=True,name='overview-details').start()
        path=overview_facts.folder(game)
        if path:
            open_button=button('Open folder',lambda *_:Gio.AppInfo.launch_default_for_uri(Path(path).as_uri(),None))
            open_button.set_valign(Gtk.Align.CENTER);open_button.set_sensitive(not self.options.demo and Path(path).is_dir())
            box.append(fact_row('Game folder',path,overview_facts.ICONS['folder'],open_button))
        return box

    def save_overlay_preference(self,key,value):
        self.settings[key]=value
        if not self.options.demo:
            fresh=library_media.load_settings(self.service.config);fresh[key]=value
            library_media.save_settings(self.service.config,fresh);self.settings.update(fresh)

    def overlay_update_details(self,report=None):
        if report is not None:
            self.overlay_refresh_review(report)
            return
        import json,overlay_status
        dialog=Adw.Dialog(title='Overlay Status',content_width=760,content_height=600)
        view=Adw.ToolbarView();view.add_top_bar(Adw.HeaderBar())
        body=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=16,margin_top=16,margin_bottom=16,margin_start=24,margin_end=24)
        summary=Gtk.Label(label='Checking installed overlays…',xalign=0,wrap=True)
        warning=Gtk.Label(xalign=0,wrap=True,visible=False);warning.add_css_class('dim-label')
        body.append(summary);body.append(warning)
        model=Gtk.StringList.new([]);factory=Gtk.SignalListItemFactory()
        def setup(_factory,item):
            box=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=4,margin_top=8,margin_bottom=12,margin_start=8,margin_end=8)
            title=Gtk.Label(xalign=0,wrap=True);title.add_css_class('heading');box.append(title)
            detail=Gtk.Label(xalign=0,wrap=True);detail.add_css_class('dim-label');box.append(detail);item.set_child(box)
        def bind(_factory,item):
            game=json.loads(item.get_item().get_string());box=item.get_child();title=box.get_first_child();detail=title.get_next_sibling()
            status={'current':'Current','update-available':'Update available','needs-attention':'Needs attention','unavailable':'Game folder unavailable'}.get(game.get('status'),'Version not verified')
            title.set_label(game['name']+' · '+status)
            when='Not recorded'
            try:
                if game.get('lastUpdated'):when=datetime.datetime.fromisoformat(game['lastUpdated']).astimezone().strftime('%x %H:%M')
            except (ValueError,TypeError):pass
            detail.set_label('Installed: '+str(game.get('installedVersion') or 'Not recorded')+' · Current: '+str(game.get('currentVersion') or 'Not available')+'\nLast updated: '+when+('\n'+game['detail'] if game.get('detail') else ''))
        factory.connect('setup',setup);factory.connect('bind',bind)
        listing=Gtk.ListView(model=Gtk.NoSelection(model=model),factory=factory)
        scroll=Gtk.ScrolledWindow(vexpand=True,hexpand=True,min_content_height=260,child=listing)
        body.append(scroll);actions=Gtk.Box(spacing=8,halign=Gtk.Align.END)
        update=button('Update all',lambda *_:(dialog.close(),self.overlay_packages_review()))
        update.add_css_class('suggested-action');update.set_sensitive(False)
        actions.append(update);actions.append(button('Close',lambda *_:dialog.close()));body.append(actions)
        view.set_content(body);dialog.set_child(view);dialog.present(self)
        alive=[True];dialog.connect('closed',lambda *_:alive.__setitem__(0,False))
        def populated(result=None,error=None):
            if not alive[0]:return False
            if error:
                summary.set_label('Overlay Status could not be read.');warning.set_label(str(error));warning.set_visible(True);return False
            games=result['games'];current=sum(game['status']=='current' for game in games)
            summary.set_label(f'{len(games)} game overlays · {current} current' if games else 'No managed game overlays are installed.')
            model.splice(0,model.get_n_items(),[json.dumps(game) for game in games])
            warning.set_label('\n'.join(result.get('warnings') or []));warning.set_visible(bool(warning.get_label()))
            update.set_sensitive(bool(games) and not self.options.demo and self.runtime_api() is not None)
            return False
        def read_status():
            try:GLib.idle_add(populated,overlay_status.snapshot(self.service.config,self.games))
            except Exception as error:GLib.idle_add(populated,None,str(error))
        threading.Thread(target=read_status,daemon=True).start()

    def overlay_refresh_review(self,report):
        updated=report.get('updated_games') or []
        skipped=report.get('skipped') or []
        blocked=report.get('blocked') or []
        badges={'repair':'Needs repair','repair-settings':'Needs repair','retry':'Try again'}
        settings_repair=list(dict.fromkeys(item['game'] for item in blocked if item.get('action')=='repair-settings' and item.get('game')))
        paths={item['game'] for item in blocked if item.get('action')=='repair' and item.get('game')}
        repair=[game for game in self.games if game['game'] in paths and game.get('installed')
                and game.get('installed_on')!='windows' and not game.get('blocked')]
        retry=report.get('status')=='pending' and any(item.get('action') in (None,'retry') for item in blocked)
        runtime=self.runtime_api()
        rows=[{'name':item['title'],'game':item.get('game') or item.get('target'),
               'detail':'Overlay updated','badge':'Updated'} for item in updated]
        rows.extend({'name':item['title'],'game':item.get('game'),'detail':item.get('detail',''),
                     'badge':item.get('badge','Current')} for item in skipped)
        attention=[{'name':item['title'],'game':item.get('game'),'reason':item.get('detail',''),
                    'badge':badges.get(item.get('action'),'Check needed')} for item in blocked]
        if report.get('error'):attention.append({'name':'Overlay update','reason':report['error'],'badge':'Check needed'})
        review={'rows':rows,'blocked':attention,
                'summary':f"{report.get('updated',0)} updated · {sum('badge' not in item for item in skipped)} already current"}
        flow=self.new_operation_flow('overlay-update-report',[])
        def fix(_review):
            if settings_repair:
                flow.dialog.force_close()
                params={'repair_settings':True,'target_games':settings_repair}
                def apply(review):
                    result=runtime.apply_review(review)
                    runtime.retry_installed_overlays(self.service.config)
                    return result
                self.bulk_review('repair-overlay-records',lambda e:runtime.overlay_packages_review(e,params),apply,
                                 ['Synchronize overlay recovery records','Game settings and original backups are kept'])
            elif repair:
                flow.dialog.force_close()
                self.launch_action('repair',targets=repair)
                if self.operation_flow is not None:
                    self.operation_flow.overlay_refresh_after_repair=True
            else:
                flow.show_working('Updating overlays…')
                self.start('Updating overlays',lambda:runtime.retry_installed_overlays(self.service.config),
                           lambda result:self.overlay_refresh_review(report if result.get('status')=='busy' else result))
        if not settings_repair and not repair and retry:flow.verb='Try again'
        flow.show_review(review,fix,enabled=bool(runtime and (settings_repair or repair or retry) and not self.busy and not self.options.demo),report=True)

    def check_overlay_refresh(self):
        import json,hashlib
        import transactions as t
        from storage import storage
        root=storage(self.service.config);path=root/'overlay-refresh.json'
        try:
            if not path.is_file():return True
            report=json.loads(path.read_text(encoding='utf-8'))
            identity=hashlib.sha256(json.dumps({key:report.get(key) for key in ('bundle','status','updated','blocked','skipped','error')},sort_keys=True).encode()).hexdigest()
            receipt=root/'overlay-refresh-notified.txt'
            if receipt.is_file() and receipt.read_text(encoding='utf-8')==identity:return True
            blocked=len(report.get('blocked') or [])
            text=f"Overlays: {report.get('updated',0)} updated · {sum('badge' not in item for item in report.get('skipped') or [])} already current"
            text+=f' · {blocked} need attention' if blocked else '. Ready to play.'
            notice=Adw.Toast.new(text);notice.set_button_label('Details');notice.set_timeout(0 if blocked else 7)
            notice.connect('button-clicked',lambda *_:self.overlay_update_details(report));self.overlay.add_toast(notice)
            t.atomic_file(receipt,identity.encode(),0o600)
        except (OSError,ValueError,t.Refusal):pass
        return True

    def overlay_settings_groups(self,game=None,on_game_saved=None):
        """Overlay preferences shared with Windows; games pick them up on their next reviewed install or repair."""
        import overlay_settings
        if not self.options.demo:
            self.settings['overlay_appearance']=library_media.load_settings(self.service.config).get('overlay_appearance',{})
        s=overlay_settings.effective(self.settings,game['game'] if game else None)
        def save(key,value):
            s[key]=value
            if game:
                self.settings['game_overlay_settings']=overlay_settings.game_edit(self.settings,game['game'],key,value)
                if not self.options.demo:library_media.save_settings(self.service.config,self.settings)
                if on_game_saved:on_game_saved()
            else:self.save_overlay_preference(key,value)
        def choice(title,subtitle,keys,captions,key,group):
            current=s.get(key,keys[0])
            widget=safe_combo_row(title=title,subtitle=subtitle,model=Gtk.StringList.new(captions),selected=keys.index(current) if current in keys else 0)
            widget.connect('notify::selected',lambda w,*_:save(key,keys[w.get_selected()]))
            group.add(widget);return widget
        def switch(title,subtitle,key,group):
            widget=Adw.SwitchRow(title=title,subtitle=subtitle,active=bool(s.get(key,library_media.DEFAULTS[key])))
            widget.connect('notify::active',lambda w,*_:save(key,w.get_active()))
            group.add(widget);return widget
        panel=Adw.PreferencesGroup(title='Overlay interface',description='Saved for this game.' if game else 'Defaults for new and inheriting games. In-game changes stay with that game.')
        choice('Overlay','Choose rtxForge to enable its panel.' if game else 'The default overlay for your games.',['game','optiscaler'],['rtxForge','Native'],'overlay_renderer',panel)
        import glass_preferences as glass
        appearance=Adw.PreferencesGroup(title='Appearance',description='Saved for this game.' if game else 'Defaults for game overlays. In-game changes stay with that game.')
        refreshing=[False];refreshers=[]
        position_rows=[]
        def changed(key,value):
            if refreshing[0]:return
            if not self.options.demo:
                fresh=library_media.load_settings(self.service.config)
                s['overlay_appearance']=overlay_settings.effective(fresh,game['game'] if game else None)['overlay_appearance']
            glass.edit(s,key,value)
            if key=='AccentMode' and value=='theme':glass.appearance(s,tint=False)
            save('overlay_appearance',s['overlay_appearance'])
            for row,mode in position_rows:row.set_visible(glass.current(s)['Layout']==mode)
            appearance.set_description('Custom appearance' if glass.current(s)['Custom'] else 'The same layouts and materials as the glass overlay.')
        def material_choice(title,key,keys,captions,parent=appearance):
            values=glass.current(s);value=values[key]
            widget=safe_combo_row(title=title,model=Gtk.StringList.new(captions),selected=keys.index(value) if value in keys else 0)
            widget.connect('notify::selected',lambda w,*_:changed(key,keys[w.get_selected()]))
            (parent.add_row if isinstance(parent,Adw.ExpanderRow) else parent.add)(widget)
            refreshers.append(lambda:widget.set_selected(keys.index(glass.current(s)[key]) if glass.current(s)[key] in keys else 0))
            return widget
        from overlay_layouts import LayoutPicker,ThemePicker
        def visual_row(title,content):
            item=Adw.PreferencesRow()
            body=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=10,margin_top=12,margin_bottom=12,margin_start=16,margin_end=16)
            body.append(Gtk.Label(label=title,xalign=0));body.append(content);item.set_child(body);appearance.add(item)
        visual_row('Layout',LayoutPicker(glass.current(s)['Layout'],lambda value:changed('Layout',value)))
        side=material_choice('Side Panel position','SidePanelSide',['left','right'],['Left','Right'])
        side.set_subtitle('Choose which edge the Side Panel opens on.')
        bar=material_choice('Bar position','BarPosition',['bottom','top'],['Bottom','Top'])
        bar.set_subtitle('Open the Bar at the top or bottom of the screen.')
        position_rows.extend([(side,'floating'),(bar,'bar')])
        def position_visibility():
            for row,mode in position_rows:row.set_visible(glass.current(s)['Layout']==mode)
        refreshers.append(position_visibility);position_visibility()
        def select_theme(mode):
            if refreshing[0]:return
            glass.appearance(s,base=mode);save('overlay_theme',mode);save('overlay_appearance',s['overlay_appearance'])
            refreshing[0]=True
            try:
                for refresh in refreshers:refresh()
            finally:refreshing[0]=False
            appearance.set_description('The same layouts and materials as the glass overlay.')
        visual_row('Surface',ThemePicker(glass.base_theme(s),select_theme))
        source_row=material_choice('Accent','AccentMode',['theme','adaptive','custom'],['None','Adaptive','Game'])
        source_row.set_subtitle('None is neutral. Game uses your Library color. Adaptive follows the scene.')
        sample_game=game or (self.games[0] if self.games else {})
        def custom_hex():return glass.current(s)['AccentColor'] or self.settings.get('game_accents',{}).get(sample_game.get('game')) or ('#'+sample_game.get('accent_class','art-a0a0a0').removeprefix('art-'))
        dot=Gtk.DrawingArea(content_width=28,content_height=28)
        def draw_custom(_area,cr,width,height):
            color=Gdk.RGBA()
            if not color.parse(custom_hex()):color.parse('#a0a0a0')
            cr.set_source_rgba(color.red,color.green,color.blue,1);cr.arc(width/2,height/2,min(width,height)/2-1,0,6.283185);cr.fill()
        dot.set_draw_func(draw_custom)
        swatch_button=Gtk.Button(child=dot,valign=Gtk.Align.CENTER,tooltip_text='Choose custom color');swatch_button.add_css_class('circular')
        custom_row=Adw.ActionRow(title='Custom color',subtitle='Choose a color or sample the poster or screen.');custom_row.add_suffix(swatch_button);appearance.add(custom_row)
        def open_custom(*_):
            initial=Gdk.RGBA();initial.parse(custom_hex())
            chooser=Gtk.ColorChooserWidget(rgba=initial,use_alpha=False,show_editor=False)
            picker=Adw.Dialog(title='Custom color',content_width=520,content_height=440)
            body=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=12,margin_top=12,margin_bottom=12,margin_start=16,margin_end=16)
            stage=Gtk.Box(spacing=16);stage.append(chooser);body.append(stage)
            source=sample_game.get('poster') or sample_game.get('capsule') or sample_game.get('hero')
            if source:
                try:
                    pix=GdkPixbuf.Pixbuf.new_from_file(str(source));poster=Gtk.Picture.new_for_filename(str(source));poster.set_size_request(88,132);poster.set_content_fit(Gtk.ContentFit.CONTAIN);poster.set_valign(Gtk.Align.START);stage.append(poster)
                    def poster_pick(_gesture,_press,x,y):
                        width,height=pix.get_width(),pix.get_height();scale=min(poster.get_width()/width,poster.get_height()/height)
                        px=int((x-(poster.get_width()-width*scale)/2)/scale);py=int((y-(poster.get_height()-height*scale)/2)/scale)
                        if 0<=px<width and 0<=py<height:
                            pixels=pix.get_pixels();at=py*pix.get_rowstride()+px*pix.get_n_channels();color=Gdk.RGBA();color.parse('#%02x%02x%02x'%tuple(pixels[at:at+3]));chooser.set_rgba(color)
                    gesture=Gtk.GestureClick();gesture.connect('released',poster_pick);poster.add_controller(gesture)
                except Exception:pass
            body.append(Gtk.Label(label='Use the eyedropper to choose any color on screen.',wrap=True,xalign=0))
            actions=Gtk.Box(spacing=8,halign=Gtk.Align.END);body.append(actions)
            def apply_color(value):changed('AccentColor',value);dot.queue_draw();picker.close()
            actions.append(button('Use game color',lambda *_:apply_color('')))
            actions.append(button('Cancel',lambda *_:picker.close()))
            def accept(*_):
                c=chooser.get_rgba();apply_color('#%02x%02x%02x'%(round(c.red*255),round(c.green*255),round(c.blue*255)))
            actions.append(button('Done',accept))
            view=Adw.ToolbarView();view.add_top_bar(Adw.HeaderBar());view.set_content(body);picker.set_child(view);picker.present(self)
        swatch_button.connect('clicked',open_custom)
        def custom_visibility(*_):custom_row.set_visible(glass.current(s)['AccentMode']=='custom')
        source_row.connect('notify::selected',custom_visibility);refreshers.append(custom_visibility);custom_visibility()
        accent_row=Adw.SwitchRow(title='Surface Tint' ,subtitle="Tint surfaces with this game's accent color.",active=glass.current(s)['Theme']==4 and glass.current(s)['AccentMode']!='theme')
        def tint_changed(widget,*_):
            if refreshing[0]:return
            glass.appearance(s,tint=widget.get_active());save('overlay_appearance',s['overlay_appearance'])
        accent_row.connect('notify::active',tint_changed);appearance.add(accent_row)
        def tint_visibility(*_):
            enabled=glass.current(s)['AccentMode']!='theme';accent_row.set_visible(enabled)
            if not enabled and accent_row.get_active():
                refreshing[0]=True
                try:accent_row.set_active(False)
                finally:refreshing[0]=False
        source_row.connect('notify::selected',tint_visibility);refreshers.append(tint_visibility);tint_visibility()
        global_row=Adw.ActionRow(title='Apply Globally',
            subtitle=("Make this game’s style the default and use it for every game." if game else 'Use this style for every game.'))
        def apply_globally(*_):
            dialog=Adw.AlertDialog(heading='Apply this style to every game?',
                body=('This becomes your default style, and every game’s overlay takes it.' if game
                      else 'Every game’s overlay takes this layout, theme and accent.')+' Each game keeps its text size, menus and shortcuts.')
            dialog.add_response('cancel','Cancel');dialog.add_response('apply','Apply Globally')
            dialog.set_response_appearance('apply',Adw.ResponseAppearance.SUGGESTED)
            dialog.set_default_response('apply');dialog.set_close_response('cancel')
            def chosen(_dialog,response):
                if response!='apply':return
                import transactions as t
                try:
                    fresh=self.settings if self.options.demo else library_media.load_settings(self.service.config)
                    self.settings.update(overlay_settings.apply_style_globally(fresh,glass.current(s),s.get('overlay_theme','clear')))
                    if not self.options.demo:library_media.save_settings(self.service.config,self.settings)
                    self.toast('Every game’s overlay now uses this style.')
                except (t.Refusal,OSError,ValueError) as error:self.toast(error)
            dialog.connect('response',chosen);dialog.present(self)
        apply_all=button('Apply Globally',apply_globally);apply_all.set_valign(Gtk.Align.CENTER)
        global_row.add_suffix(apply_all)
        material_choice('Original labels','OriginalLabels',[0,1],['Off','On'])
        material_choice('Text size','TextSize',[20,22,24],['Aa  Smaller','Aa  Default','Aa  Larger'])
        material_choice('Motion effects','Motion',[1,0],['On','Off'])
        material_choice('Hotkey notifications','ShowNotifications',[1,0],['On','Off'])
        appearance.add(global_row)
        notifications=Adw.PreferencesGroup(title='Status and notifications')
        switch('Welcome message','Show the rtxForge message at startup.','overlay_welcome',notifications)
        choice('Welcome position',None,list(overlay_settings.POSITIONS),['Top center','Top left','Top right','Bottom left','Bottom right'],'overlay_welcome_position',notifications)
        switch('Live feature statistics',None,'overlay_live_stats',notifications)
        shortcut=Adw.PreferencesGroup(title='Shortcut',description='Opens the rtxForge panel in game. Insert stays with OptiScaler\u2019s own menu.')
        shortcut_row=Adw.ActionRow(title='Panel shortcut',subtitle=overlay_shortcut.display(s.get('panel_hotkey')))
        record=Gtk.Button(label='Record',valign=Gtk.Align.CENTER)
        reset=Gtk.Button(label='Reset',valign=Gtk.Align.CENTER)
        disable=Gtk.Button(label='Disable',valign=Gtk.Align.CENTER)
        for widget in (record,reset,disable):shortcut_row.add_suffix(widget)
        shortcut.add(shortcut_row)
        def store(value):
            save('panel_hotkey',value)
            shortcut_row.set_subtitle(overlay_shortcut.display(value))
            record.set_label('Record')
        keys=Gtk.EventControllerKey();keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        def pressed(_controller,keyval,_code,state):
            if record.get_label()!='Press a key\u2026':return False
            name=Gdk.keyval_name(keyval) or ''
            if name=='Escape':
                record.set_label('Record');shortcut_row.set_subtitle(overlay_shortcut.display(s.get('panel_hotkey')));return True
            try:
                value=overlay_shortcut.compose(name,bool(state&Gdk.ModifierType.CONTROL_MASK),bool(state&Gdk.ModifierType.ALT_MASK),bool(state&Gdk.ModifierType.SHIFT_MASK))
            except overlay_shortcut.ShortcutError as error:
                shortcut_row.set_subtitle(str(error));return True
            if value is not None:store(value)
            return True
        keys.connect('key-pressed',pressed);record.add_controller(keys)
        def start_recording(*_):
            record.set_label('Press a key\u2026');shortcut_row.set_subtitle('Press the new shortcut, or Escape to cancel.');record.grab_focus()
        record.connect('clicked',start_recording)
        reset.connect('clicked',lambda *_:store(overlay_shortcut.DEFAULT))
        disable.connect('clicked',lambda *_:store('Disabled'))
        optiscaler=Adw.PreferencesGroup(title='OptiScaler',description='Its own menu stays available alongside rtxForge. Hiding it never turns off NR or MFG.')
        switch('OptiScaler Menu','Allow the native OptiScaler menu in game.','optiscaler_ui',optiscaler)
        switch('OptiScaler Intro','Show OptiScaler\u2019s welcome banner when a game starts.','optiscaler_intro',optiscaler)
        choice('OptiScaler Shortcut',None,['Insert','F8','Disabled'],['Insert','F8','Disabled'],'optiscaler_hotkey',optiscaler)
        reshade=Adw.PreferencesGroup(title='ReShade',description='For games set up with the Feeder route.')
        switch('ReShade Menu','Allow the ReShade overlay and gamepad navigation.','reshade_ui',reshade)
        switch('ReShade Welcome','Show ReShade\u2019s first-run guide. Its short loading banner can\u2019t be turned off.','reshade_intro',reshade)
        vulkan=Adw.PreferencesGroup(title='Vulkan MFG overlay')
        switch('Native MFG menu and hint','Optional advanced menu; frame generation keeps running when hidden.','vulkan_mfg_native_menu',vulkan)
        installed=Adw.PreferencesGroup(title='Game overlays',description='Check installed versions or apply defaults to existing games.')
        if not game:
            reset_row=Adw.ActionRow(title='Reset game overlays',subtitle='Apply these defaults to every overlay. Close games first.')
            def reset_overlays(*_):
                self.settings['game_overlay_settings']={}
                if not self.options.demo:library_media.save_settings(self.service.config,self.settings)
                self.toast('All game overlays now use your defaults.')
            reset_all=button('Apply defaults to all overlays',reset_overlays);reset_all.set_valign(Gtk.Align.CENTER)
            reset_row.add_suffix(reset_all)
        history=row('Overlay Status','Installed overlays, current versions and last update dates.')
        details=button('View status',lambda *_:self.overlay_update_details());details.set_valign(Gtk.Align.CENTER);history.add_suffix(details);installed.add(history)
        if not game:
            installed.add(reset_row)
            if not self.options.demo:
                import json
                from storage import storage
                try:
                    path=storage(self.service.config)/'overlay-refresh.json'
                    if path.is_file():
                        results=row('Overlay update results','Review updated games and items that need attention.')
                        def show_results(*_):
                            try:self.overlay_refresh_review(json.loads(path.read_text(encoding='utf-8')))
                            except (OSError,ValueError):self.toast('Overlay update results could not be read.')
                        show=button('View results',show_results);show.set_valign(Gtk.Align.CENTER);results.add_suffix(show);installed.add(results)
                except (OSError,RuntimeError):pass
        else:
            item=row('Update this overlay','Review package and native menu changes for this game.')
            action=button('Update overlay',lambda *_:self.overlay_packages_review(game));action.set_valign(Gtk.Align.CENTER);action.set_sensitive(self.runtime_api() is not None and not self.options.demo and game.get('installed',False))
            item.add_suffix(action);installed.add(item)
        return [panel,appearance,notifications,shortcut,optiscaler,reshade,vulkan,installed]

    def game_overlay_card(self,game):
        card=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=12,hexpand=True)
        def build():
            child=card.get_first_child()
            while child:
                following=child.get_next_sibling();card.remove(child);child=following
            inherited=game['game'] not in self.settings.get('game_overlay_settings',{})
            defaults=Adw.SwitchRow(title='Use app overlay settings',subtitle='Turn off to customize this game’s overlay.',active=inherited)
            group=Adw.PreferencesGroup();group.add(defaults);card.append(group)
            options=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=16,sensitive=not inherited)
            syncing=[False]
            def custom_saved():
                syncing[0]=True;defaults.set_active(False);syncing[0]=False;options.set_sensitive(True)
            sections=self.overlay_settings_groups(game,custom_saved)
            card.append(sections[1])
            for section in (sections[0],*sections[2:-1]):options.append(section)
            card.append(options);card.append(sections[-1])
            def inherit(widget,*_):
                if syncing[0]:return
                import overlay_settings
                values=self.settings.setdefault('game_overlay_settings',{})
                if widget.get_active():values.pop(game['game'],None)
                else:values[game['game']]={k:v for k,v in overlay_settings.effective(self.settings).items() if k!='overlay_renderer'}
                if not self.options.demo:library_media.save_settings(self.service.config,self.settings)
                build()
            defaults.connect('notify::active',inherit)
        build();return card

    def global_settings_groups(self):
        """One-time NR/MFG change for every installed game, reviewed first (Windows Global)."""
        group=Adw.PreferencesGroup(title='Global Settings',description='Apply changes to installed games after review. New installs keep using your presets. Running games, anti-cheat titles and changed files are skipped.')
        nr_keys=[None,True,False];nr=safe_combo_row(title='Neural Rendering',model=Gtk.StringList.new(['Leave as is','On','Off']),selected=0)
        mfg_keys=[None,-1,0,2,3,4,5,6];mfg=safe_combo_row(title='Multi-Frame Generation',subtitle='Feeder games take NR only.',
                                                        model=Gtk.StringList.new(['Leave as is','Follow the game','Off','2×','3×','4×','5×','6×']),selected=0)
        group.add(nr);group.add(mfg)
        item=row('Review Installed Games','See exactly which games change before applying.')
        action=button('Review',lambda *_:self.global_review(nr_keys[nr.get_selected()],mfg_keys[mfg.get_selected()]),'suggested-action')
        action.set_valign(Gtk.Align.CENTER);action.set_sensitive(self.runtime_api() is not None)
        item.add_suffix(action);group.add(item)
        return [group]

    def tuning_differs(self,widgets,source):
        """True when an editable control differs from the saved values."""
        for key,widget in widgets.items():
            if not widget.get_sensitive():continue
            if key=='mfg_multiplier':
                if widget.values()!=mfg_choice.to_values(*mfg_choice.from_values(source)):return True
            elif key=='feature_controls':
                if widget.legacy:
                    if widget.get_value()['intensity']!=source.get('nr_strength') or widget.get_value()['sharpness']!=source.get('sharpening_strength'):return True
                elif widget.get_value()!=FeaturePresets.normalized(source.get(key,{})):return True
            elif round(float(widget.get_value()),1)!=source.get(key):return True
        return False

    def chosen_strength(self):return self.tuning_values(self.tuning_widgets)['nr_strength']
    def defaults_changed(self):
        saved=dict(self.settings);saved.update(mfg_choice.to_values(*mfg_choice.from_values(self.settings)))
        # Compare the controls the editor starts from (tuning_controls), not the raw setting: a fresh
        # install saves no feature controls, and the editor fills them from the saved NR and sharpening.
        features=saved.get('feature_controls') or {}
        if not features or saved.get('runtime_provider')!='skynizz':
            features={**features,'intensity':round(float(saved.get('nr_strength',2.0)),1),
                      'sharpness':round(float(saved.get('sharpening_strength',0.5)),1),
                      'enabled':int(bool(saved.get('nr_on_launch',False)))}
        saved['feature_controls']=FeaturePresets.normalized(features)
        return any(saved.get(k)!=v for k,v in self.tuning_values(self.tuning_widgets).items())
    def strength_changed(self,*_):
        self.reset_all.text_label.set_text('Reset')
        if hasattr(self,'profile_group'):self.controls()
        self.sync_preset_bar()
    def defaults_applied(self,values):
        self.settings.update(values);self.strength_changed()
    def reset_library_settings(self,*_):
        for key,widget in self.tuning_widgets.items():
            if key=='mfg_multiplier':widget.set_values(self.settings)
            else:widget.set_value(self.settings[key])
        self.apply_library_settings()
    def apply_library_settings(self,*_):
        if self.games and any(g.get('installed') for g in self.games):self.launch_scoped('reset',visual_settings=self.tuning_values(self.tuning_widgets));return
        values=self.tuning_values(self.tuning_widgets)
        if self.options.demo:self.defaults_applied(values);return
        self.start('Saving defaults',lambda:self.service.save_visual_defaults(values),lambda _:(self.defaults_applied(values),self.toast('Defaults saved for new installs.')))
    def filter_changed(self,toggle,key):
        if toggle.get_active():self.filter=key;self.filter_games()
    def close_request(self,*_):
        if self.app_update_applying:return True
        if (not self.app_update_close_allowed and self.pending_app_update
                and self.settings.get('auto_update',True) and not self.busy):
            self.apply_pending_app_update(False);return True
        if self.busy and self.task_kind!='art':self.toast('Please wait for the current file operation to finish.');return True
        if self.busy:self.cancel_art.set()
        if getattr(self,'controller_source',0):
            GLib.source_remove(self.controller_source);self.controller_source=0
            self.controller.close()
        return False
    def tick(self):
        if self.busy:self.operation_elapsed.set_text(f'{int(time.monotonic()-self.started)}s')
        return True
    def controls(self):
        enabled=not self.busy or self.task_kind=='art'
        compatible=bool(self.hardware_info and self.hardware_info['ready'])
        self.install_all.set_sensitive(enabled and bool(self.games) and compatible);self.uninstall_all.set_sensitive(enabled and bool(self.games))
        self.reset_all.set_sensitive(enabled and self.defaults_changed())
        self.apply_presets.set_sensitive(enabled and bool(self.configured_games()))
        self.sync_presets_page()
        for widget in self.tuning_widgets.values():widget.set_sensitive(enabled)
        for entry in self.cards.values():
            primary=entry.get(
                'primary'
            )

            if primary is not None:
                primary.set_sensitive(
                    enabled
                    and compatible
                    and not entry['data'].get(
                        'blocked'
                    )
                )
        for root in list(
            getattr(
                self,
                'list_action_cells',
                {},
            ).values()
        ):
            game=getattr(
                root,
                '_game',
                None,
            )

            if game is None:
                continue

            root._primary.set_sensitive(
                enabled and self.list_primary_enabled(game,compatible)
            )

            root._more.set_sensitive(
                enabled
            )

        selected_any=bool(
            self.selected_game_ids
        )

        for i,b in enumerate(
            self.action_buttons
        ):
            b.set_sensitive(
                enabled
                and (
                    compatible
                    or i in (
                        2,
                        3,
                    )
                )
                and selected_any
            )
        self.refresh_action.set_enabled(
            enabled
        )
        self.add_folder_action.set_enabled(
            enabled
        )

        for b in (
            self.profile_group,
            self.update_dlss_button,
            *self.view_buttons.values(),
        ):
            b.set_sensitive(
                enabled
            )
    def event(self,event):
        if event['kind']=='progress':
            flow=getattr(self,'operation_flow',None)
            if flow is not None and not flow.closed and flow.stage in ('checking','progress'):
                (flow.checking_event if flow.stage=='checking' else flow.progress_event)(event)
                self.show_operation_status(event['label'])
                return False
            state=getattr(self,'review_check_state',None)
            if state and self.dialog is state['dialog']:
                self.review_check_event(event,state)
                self.show_operation_status(event['label'])
                return False
            self.show_operation_status(event['label']);self.update_progress_art(event.get('game',''))
            if getattr(self,'job_label',None):
                self.job_caption.set_text(user_messages.friendly_status(event['label']))
                if 'fraction' in event:
                    self.job_bar.set_fraction(event['fraction'])
                    self.job_counter.set_text(str(event['current'])+' of '+str(event['total'])+' games')
        elif event['kind']=='art':
            game=next(
                (
                    candidate
                    for candidate in self.games
                    if candidate.get(
                        'game'
                    )==event[
                        'game'
                    ]
                ),
                None,
            )

            if game is not None:
                game.update(
                    event[
                        'data'
                    ]
                )

            card=self.cards.get(
                event['game']
            )

            if card:
                card[
                    'data'
                ].update(
                    event[
                        'data'
                    ]
                )
                self.paint_card(
                    card
                )

            if (
                game is not None
                and self.settings.get(
                    'library_view',
                    'posters',
                )=='list'
            ):
                self._column_refresh_game(
                    game
                )
            if getattr(self,'detail_game',None)==event['game'] and self.dialog==getattr(self,'detail_dialog',None) and event['data'].get('hero'):
                try:self.detail_banner.set_paintable(Gdk.Texture.new_from_filename(event['data']['hero']))
                except Exception:pass
        else:self.log.append(event['text']);self.log=self.log[-400:]
        return False
    def start(self,title,action,done,kind='work'):
        if self.busy:
            if self.task_kind=='art':self.pending=(title,action,done,kind);self.cancel_art.set();self.show_operation_status('Finishing current artwork request…')
            return
        self.busy=True;self.task_kind=kind;self.started=time.monotonic();self.operation_elapsed.set_text('');self.show_operation_status(title);self.controls()
        # Results arrive at default priority: a running animation (spinner,
        # pulsing bar) must never hold back progress or completion.
        def deliver(callback,*args):
            GLib.idle_add(callback,*args,priority=GLib.PRIORITY_DEFAULT)
        def run_task():
            try:
                with ui.report_to(lambda e:deliver(self.event,e)):result=action()
            except Exception as ex:deliver(self.finished,None,done,(str(ex),traceback.format_exc()))
            else:deliver(self.finished,result,done,None)
        threading.Thread(target=run_task,daemon=False).start()
    def finished(self,result,done,error):
        self.busy=False;self.task_kind='';self.controls()
        if getattr(self,'operation_cancel',None) is not None and self.operation_cancel.is_set() and (not getattr(self,'operation_executing',False) or (error and 'operation_session.Cancelled' in error[1])):
            self.operation_cancel=None
            flow=getattr(self,'operation_flow',None)
            if flow is not None and not flow.closed and flow.stage=='progress':
                message = error[0] if error and error[0].startswith('Update cancelled.') else 'Changes to the games in progress were undone.'
                self.show_operation_status('Cancelled',True,'process-stop-symbolic')
                self.finish_progress(False,message,title='Cancelled')
                return
            if self.dialog:self.dialog.force_close()
            self.dialog=None;self.job_label=None;self.show_operation_status('Cancelled · changes undone',True,'process-stop-symbolic')
            previous=getattr(self,'operation_previous',None)
            if previous:self.details(previous)
            return
        if error:
            self.log.append(error[1]);self.show_operation_status('Stopped · details available in Activity',True,'dialog-warning-symbolic');self.error(error[0])
        else:
            try:done(result)
            except Exception as ex:
                self.log.append(traceback.format_exc());self.show_operation_status('Stopped · details available in Activity',True,'dialog-warning-symbolic');self.error(str(ex))
            else:self.show_operation_status('Completed',True)
        if self.pending:
            task=self.pending;self.pending=None;self.start(*task)
        return False
    def snapshot_library_texture(self):
        """Freeze the main library content for result-screen blur."""
        widget=self.overlay

        width=max(1,widget.get_width())
        height=max(1,widget.get_height())

        paint=Gtk.WidgetPaintable.new(widget)
        snapshot=Gtk.Snapshot()
        paint.snapshot(snapshot,width,height)

        node=snapshot.to_node()
        if node is None:
            return None

        rect=Graphene.Rect()
        rect.init(0,0,width,height)

        return self.get_renderer().render_texture(node,rect)

    def enable_dialog_resize(
        self,
        dialog,
        min_width=640,
        min_height=480,
    ):
        """Allow pointer resizing from the dialog's bottom-right edge."""

        try:
            dialog.set_presentation_mode(
                Adw.DialogPresentationMode.FLOATING
            )
        except Exception:
            pass

        EDGE=24

        state={
            'active':False,
            'width':0,
            'height':0,
        }

        def near_corner(x,y):
            return (
                x>=max(
                    0,
                    dialog.get_width()-EDGE,
                )
                and
                y>=max(
                    0,
                    dialog.get_height()-EDGE,
                )
            )

        motion=Gtk.EventControllerMotion()

        def motion_cb(_controller,x,y):
            try:
                dialog.set_cursor_from_name(
                    'se-resize'
                    if near_corner(x,y)
                    else 'default'
                )
            except Exception:
                pass

        motion.connect(
            'motion',
            motion_cb,
        )

        dialog.add_controller(
            motion
        )

        drag=Gtk.GestureDrag()

        def drag_begin(_gesture,x,y):
            state['active']=near_corner(
                x,
                y,
            )

            if not state['active']:
                return

            state['width']=max(
                min_width,
                dialog.get_content_width(),
            )

            state['height']=max(
                min_height,
                dialog.get_content_height(),
            )

        def drag_update(_gesture,dx,dy):
            if not state['active']:
                return

            max_width=max(
                min_width,
                self.get_width()-24,
            )

            max_height=max(
                min_height,
                self.get_height()-24,
            )

            width=max(
                min_width,
                min(
                    max_width,
                    round(
                        state['width']+dx
                    ),
                ),
            )

            height=max(
                min_height,
                min(
                    max_height,
                    round(
                        state['height']+dy
                    ),
                ),
            )

            dialog.set_content_width(
                width
            )
            dialog.set_content_height(
                height
            )

        def drag_end(*_):
            state['active']=False

        drag.connect(
            'drag-begin',
            drag_begin,
        )
        drag.connect(
            'drag-update',
            drag_update,
        )
        drag.connect(
            'drag-end',
            drag_end,
        )

        dialog.add_controller(
            drag
        )


    def open_panel(
        self,
        title,
        width=730,
        height=620,
        show_close=True,
        resizable=False,
        embedded=False,
    ):
        if self.dialog:
            self.dialog.force_close()

        resizable=resizable and not gamescope_session() and not (hasattr(self,'input_stack') and self.input_stack.get_visible_child_name()=='couch')
        if embedded:
            resizable=False
            dialog=EmbeddedDetails(self,title)
        elif resizable:
            dialog=ResizablePanelWindow(
                self,
                title,
                width,
                height,
            )
        else:
            dialog=PresentationDialog(
                self,
                title=title,
                content_width=width,
                content_height=height,
            )

        self.dialog=dialog
        dialog.add_css_class('modal-panel')
        self.job_label=None

        box=Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
        )
        dialog.set_child(box)
        box.add_css_class('panel-shell')

        header=Adw.HeaderBar()
        header.set_show_end_title_buttons(
            show_close
        )
        header.set_show_start_title_buttons(
            False
        )
        header.set_title_widget(
            Adw.WindowTitle(
                title=title
            )
        )
        box.append(header)

        scroll=Gtk.ScrolledWindow(
            vexpand=True,
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            # height -1: the panel is as tall as its content.
            propagate_natural_height=height<0,
        )
        box.append(scroll)

        body=Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=16,
        )
        body.add_css_class(
            'panel-body'
        )
        scroll.set_child(body)

        foot=Gtk.Box(
            spacing=10,
            halign=Gtk.Align.END,
        )
        margins(
            foot,
            24,
        )
        box.append(foot)

        if resizable:
            dialog.present()
        else:
            dialog.present(self)

        return dialog,body,foot

    def organize_pages(self,body,sections):
        dialog=self.dialog
        shell=dialog.get_child()

        # open_panel() initially creates:
        #
        #   header
        #   scroll -> body
        #   footer
        #
        # Settings replaces that generic dialog composition with a
        # GNOME Settings-style split layout whose sidebar owns the full
        # left edge from top to bottom.
        old_header=shell.get_first_child()
        old_scroll=old_header.get_next_sibling()
        footer=old_scroll.get_next_sibling()

        old_scroll.set_child(None)
        shell.remove(footer)
        dialog.set_child(None)

        root=Gtk.Box(
            hexpand=True,
            vexpand=True,
        )

        sidebar=Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            width_request=236,
            vexpand=True,
        )
        sidebar.add_css_class(
            'settings-sidebar-surface'
        )

        sidebar_header=Gtk.Box()
        sidebar_header.add_css_class(
            'settings-sidebar-header'
        )

        sidebar_title=label(
            'Settings',
            'title-2',
        )
        sidebar_header.append(
            sidebar_title
        )
        sidebar.append(
            sidebar_header
        )

        nav=Gtk.ListBox(
            selection_mode=Gtk.SelectionMode.SINGLE,
            valign=Gtk.Align.FILL,
            vexpand=True,
        )
        nav.add_css_class(
            'settings-navigation'
        )
        sidebar.append(
            nav
        )

        main=Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            hexpand=True,
            vexpand=True,
        )
        main.add_css_class(
            'settings-main-surface'
        )

        page_title=Adw.WindowTitle(
            title=sections[0][0] if sections else 'Settings',
        )

        header=Adw.HeaderBar()
        header.set_show_start_title_buttons(False)
        header.set_show_end_title_buttons(True)
        header.set_title_widget(
            page_title
        )
        settings_window_handle=Gtk.WindowHandle()
        settings_window_handle.set_hexpand(
            True
        )
        settings_window_handle.set_child(
            header
        )

        main.append(
            settings_window_handle
        )

        stack=Gtk.Stack(
            transition_type=Gtk.StackTransitionType.CROSSFADE,
            hexpand=True,
            vexpand=True,
        )
        main.append(
            stack
        )

        # Reuse the existing footer object so show_settings() can append
        # Save Settings normally after this layout has been created.
        footer.add_css_class(
            'settings-footer'
        )
        main.append(
            footer
        )

        root.append(
            sidebar
        )
        root.append(
            main
        )

        dialog.set_child(
            root
        )

        icons={
            'Graphics':'video-display-symbolic',
            'Library':'input-gaming-symbolic',
            'Gaming Mode':'input-gaming-symbolic',
            'Appearance':'applications-graphics-symbolic',
            'System':'computer-symbolic',
            'Recovery':'document-revert-symbolic',
            'About':'help-about-symbolic',
            'Overlay':'view-reveal-symbolic',
            'Global':'emblem-system-symbolic',
        }

        for title,items in sections:
            page=Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=28,
            )
            page.add_css_class(
                'settings-content'
            )

            for item in items:
                page.append(
                    item
                )

            scroll=Gtk.ScrolledWindow(
                hscrollbar_policy=Gtk.PolicyType.NEVER,
                vexpand=True,
            )
            clamp=Adw.Clamp(child=page,maximum_size=800,tightening_threshold=600)
            scroll.set_child(clamp)

            stack.add_titled(
                scroll,
                title,
                title,
            )

            nav_row=Gtk.ListBoxRow()

            line=Gtk.Box(
                spacing=12,
                valign=Gtk.Align.CENTER,
            )

            line.append(
                Gtk.Image.new_from_icon_name(
                    icons.get(
                        title,
                        'preferences-system-symbolic',
                    )
                )
            )

            line.append(
                label(title)
            )

            nav_row.set_child(
                line
            )
            nav_row.page_name=title

            nav.append(
                nav_row
            )

        def selected(_nav,row):
            if row is None:
                return

            stack.set_visible_child_name(
                row.page_name
            )

            page_title.set_title(
                row.page_name
            )

        nav.connect(
            'row-selected',
            selected,
        )

        first=nav.get_row_at_index(0)

        if first is not None:
            nav.select_row(
                first
            )

        return stack

    def details_button(self,content):
        if not isinstance(content,Gtk.Widget):
            raw=label(content)
            raw.set_selectable(True)
            raw.set_max_width_chars(56)
            content=Gtk.ScrolledWindow(max_content_height=280,propagate_natural_height=True,
                                       hscrollbar_policy=Gtk.PolicyType.NEVER)
            content.set_child(raw)
        if isinstance(content,Gtk.ScrolledWindow):
            content.set_min_content_width(280)
            content.set_max_content_width(440)
            content.set_propagate_natural_width(True)
        popover=Gtk.Popover()
        popover.set_child(content)
        info=Gtk.MenuButton(icon_name='dialog-information-symbolic',tooltip_text='Show details',
                            halign=Gtk.Align.START,valign=Gtk.Align.CENTER)
        info.add_css_class('flat')
        info.add_css_class('circular')
        info.set_popover(popover)
        return info

    def error(self,message):
        flow=getattr(self,'operation_flow',None)
        if flow is not None and not flow.closed and flow.stage in ('checking','progress','working'):
            self.finish_progress(False,str(message));return
        if self.dialog==getattr(self,'progress_dialog',None) and getattr(self,'job_label',None):
            box=self.progress_shell.get_last_child();self.finish_progress(False,str(message),box.get_last_child());return
        d,b,f=self.open_panel('Could Not Finish',width=580,height=360,show_close=False)
        status=Gtk.Box(spacing=8)
        status.append(label(user_messages.friendly_error(message)))
        status.append(self.details_button(message))
        b.append(status)
        f.append(button('Close',lambda *_:d.close()))
    def scan(self):
        if self.options.demo:return
        extra=list(self.settings['extra_folders']);self.start('Checking hardware and scanning libraries',lambda:{'hardware':self.service.hardware(),'games':self.service.scan_all(extra)},self.scanned)
    def scanned(self,result):
        self.hardware_info=result['hardware'];self.hardware_label.set_text(self.hardware_info['gpu']+' · '+('Hardware check passed' if self.hardware_info['ready'] else 'Install unavailable — see Settings'));self.show_games(result['games'])
        detected=[g for g in self.games if self.adoptable(g)]
        if detected:
            self.toast(f'{len(detected)} existing setup'+('s' if len(detected)!=1 else '')+' detected. Open a game marked Detected to adopt it.')
        self.open_support_link()
    def choose_folder(self,*_):
        if gamescope_session():
            dialog=Adw.Dialog(
                title='Add Game Folder',
                content_width=520,
                content_height=190,
            )

            try:
                dialog.set_presentation_mode(
                    Adw.DialogPresentationMode.FLOATING
                )
            except Exception:
                pass

            shell=Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=14,
            )
            margins(
                shell,
                18,
            )

            shell.append(
                label(
                    'Enter the full path to the folder containing your games.',
                    'dim-label',
                )
            )

            path_entry=Gtk.Entry(
                placeholder_text='/var/mnt/Games',
            )
            path_entry.set_hexpand(
                True
            )
            shell.append(
                path_entry
            )

            actions=Gtk.Box(
                spacing=8,
                halign=Gtk.Align.END,
            )

            actions.append(
                button(
                    'Cancel',
                    lambda *_:dialog.close(),
                )
            )

            def add_path(*_):
                path=path_entry.get_text().strip()

                if not path:
                    return

                folder=Path(path).expanduser()

                if not folder.is_dir():
                    self.toast(
                        'That folder does not exist.'
                    )
                    return

                value=str(
                    folder.resolve()
                )

                if value not in self.settings['extra_folders']:
                    self.settings['extra_folders'].append(
                        value
                    )

                dialog.close()

                if self.options.demo:
                    return

                self.start(
                    'Saving game folder',
                    lambda:library_media.save_settings(
                        self.service.config,
                        self.settings,
                    ),
                    lambda _:self.scan(),
                )

            actions.append(
                button(
                    'Add Folder',
                    add_path,
                    'suggested-action',
                )
            )

            shell.append(
                actions
            )

            dialog.set_child(
                shell
            )
            dialog.present(
                self
            )
            return

        d=Gtk.FileChooserNative(title='Add a game folder',transient_for=self,action=Gtk.FileChooserAction.SELECT_FOLDER,accept_label='Add game')
        def selected(dialog,response):
            if response==Gtk.ResponseType.ACCEPT:
                path=dialog.get_file().get_path()
                if path and path not in self.settings['extra_folders']:
                    self.settings['extra_folders'].append(path)
                    self.start('Saving game folder',lambda:library_media.save_settings(self.service.config,self.settings),lambda _:self.scan())
            dialog.destroy()
        d.connect('response',selected);d.show()
    def show_games(self,games,art=True):
        # Capture gallery checkbox state before replacing widgets.
        for game_id,entry in self.cards.items():
            check=entry.get(
                'check'
            )

            if (
                check is not None
                and check.get_active()
            ):
                self.selected_game_ids.add(
                    game_id
                )

        previous={
            g['game']:g
            for g in self.games
        }

        clear(
            self.flow
        )

        self.ghost_slots=[]
        # Removed entries stay removed across rescans; their files are untouched.
        removed=set(self.settings.get('removed_games') or [])
        games=[g for g in games if g.get('game') not in removed]
        self.games=games
        self.cards={}

        valid_ids={
            g['game']
            for g in games
        }

        self.selected_game_ids.intersection_update(
            valid_ids
        )

        view=self.settings.get(
            'library_view',
            'posters',
        )

        self.library_stack.set_visible_child_name(
            'list'
            if view=='list'
            else 'gallery'
        )

        self.flow.set_max_children_per_line(
            12
        )
        self.flow.set_min_children_per_line(
            1
        )
        self.flow.set_homogeneous(
            True
        )

        media=library_media.LibraryMedia(
            self.service.config,
            {
                **self.settings,
                'online_art':False,
            },
        )

        for game in games:
            for key in (
                'poster',
                'hero',
                'capsule',
                'art_credit',
                'art_link',
                'hero_credit',
                'hero_link',
                'accent_class',
            ):
                if (
                    key
                    in previous.get(
                        game['game'],
                        {},
                    )
                ):
                    game.setdefault(
                        key,
                        previous[
                            game['game']
                        ][key],
                    )

            if self.options.demo:
                try:
                    local_art=media.steam_art(
                        game
                    )

                    for art_key,art_value in local_art.items():
                        if (
                            art_value
                            and not game.get(
                                art_key
                            )
                        ):
                            game[
                                art_key
                            ]=art_value
                except Exception:
                    pass

            else:
                game.update(
                    media.enrich(
                        game
                    )
                )

            game[
                'test_record'
            ]=(
                game_notes.load(
                    self.service.config,
                    game['game'],
                )
                if not self.options.demo
                else game.get(
                    'test_record',
                    {
                        'status':'Untested',
                        'notes':'',
                    },
                )
            )

        if view=='list':
            self._column_reload_store()

        else:
            for game in games:
                self.make_card(
                    game
                )

                entry=self.cards[
                    game['game']
                ]

                if (
                    game['game']
                    in self.selected_game_ids
                ):
                    entry[
                        'check'
                    ].set_active(
                        True
                    )

            self.resize_library_art(
                self.settings.get(
                    'art_scale',
                    100,
                )
            )

        count=sum(
            g.get(
                'installed',
                False,
            )
            for g in games
        )

        libs=len(
            set(
                g.get(
                    'library',
                    '',
                )
                for g in games
            )
        )

        self.stats.set_text(
            f'{len(games)} game{"" if len(games)==1 else "s"} · '
            f'{libs} location{"" if libs==1 else "s"} · '
            f'{count} OptiScaler install{"" if count==1 else "s"} detected'
        )

        self.filter_games()

        if (
            art
            and self.settings[
                'online_art'
            ]
            and games
        ):
            self.fetch_media()


    def library_card_geometry(
        self,
        value=None,
        view=None,
    ):
        """Return one canonical geometry for every card in a view."""

        if value is None:
            value=self.settings.get(
                'art_scale',
                100,
            )

        try:
            value=int(
                round(
                    float(value)
                )
            )
        except (TypeError,ValueError):
            value=100

        value=max(
            50,
            min(
                150,
                value,
            ),
        )

        if view is None:
            view=self.settings.get(
                'library_view',
                'posters',
            )

        position=(
            value-50
        )/100.0

        # Small cards may allow a two-line title.
        # Every card in the view gets the same footer height;
        # unused title space becomes flexible space above Details.
        info_height=(
            62
            if value < 75
            else 52
        )

        if view=='capsules':
            # Wide Capsule never gets microscopic.
            width=int(
                round(
                    220
                    + (
                        340-220
                    )*position
                )
            )
            ratio=290/136

        elif view=='posters':
            # Posters retain a larger visual footprint because
            # their 2:3 frame is substantially taller.
            width=int(
                round(
                    140
                    + (
                        220-140
                    )*position
                )
            )
            ratio=2/3

        else:
            width=54
            ratio=2/3
            info_height=0

        height=max(
            1,
            int(
                round(
                    width/ratio
                )
            ),
        )

        total_height=(
            height
            + info_height
            + (
                4
                if view!='list'
                else 0
            )
        )

        return (
            value,
            width,
            height,
            info_height,
            total_height,
            ratio,
        )


    def page_side_margin(self,width):
        """One centered column: 3% side margins (16–56 px), at most 1600 px wide."""
        side=max(16,min(56,round(width*0.03)))
        if width-side*2>1600:side=(width-1600)//2
        return side

    def apply_page_margins(self,side):
        for widget in (getattr(self,'library_viewbar',None),getattr(self,'dashboard_top',None),getattr(self,'column_scroll',None)):
            if widget is not None and widget.get_margin_start()!=side:
                widget.set_margin_start(side);widget.set_margin_end(side)

    def resize_library_art(self,value=None):
        """Use the viewport solver for initial cards and subsequent resizes."""
        self.update_library_spacing()


    def make_card(self,game):
        view=self.settings.get(
            'library_view',
            'posters',
        )

        (
            _art_value,
            width,
            height,
            info_height,
            total_height,
            ratio,
        )=self.library_card_geometry(
            self.settings.get(
                'art_scale',
                100,
            ),
            view,
        )

        # List mode is rendered by Gtk.ColumnView and never reaches
        # this FlowBox card builder.

        card=FixedLibraryCard(
            orientation=Gtk.Orientation.VERTICAL,
        )
        card.fixed_width=width+4
        card.fixed_height=total_height
        card.set_overflow(
            Gtk.Overflow.HIDDEN
        )

        card.add_css_class('game-card')
        card.set_size_request(
            width+4,
            total_height,
        )

        if view!='list':
            card.set_halign(
                Gtk.Align.FILL
            )
            card.set_hexpand(
                True
            )
            card.set_overflow(
                Gtk.Overflow.HIDDEN
            )

        overlay=Gtk.Overlay(
            valign=Gtk.Align.START,
        )
        overlay.add_css_class(
            'gallery-artwork-frame'
        )
        overlay.set_margin_start(3)
        overlay.set_margin_end(3)
        overlay.set_margin_top(3)
        overlay.set_overflow(
            Gtk.Overflow.HIDDEN
        )
        overlay.set_size_request(
            width,
            height,
        )
        overlay.set_halign(
            Gtk.Align.FILL
        )
        overlay.set_hexpand(
            True
        )
        card.append(
            overlay
        )

        pic=CoverPicture(
            content_fit=Gtk.ContentFit.COVER,
            can_shrink=True,
        )
        pic.add_css_class('poster')
        pic.cover_width=width
        pic.cover_ratio=ratio
        pic.set_size_request(
            width,
            height,
        )
        pic.set_halign(
            Gtk.Align.FILL
        )
        pic.set_hexpand(
            True
        )

        click=ArtworkButton(
            child=pic
        )
        click.add_css_class(
            'poster-button'
        )
        click.set_size_request(
            width,
            height,
        )
        click.set_halign(
            Gtk.Align.FILL
        )
        click.set_hexpand(
            True
        )
        click.set_overflow(
            Gtk.Overflow.HIDDEN
        )
        pic.set_overflow(
            Gtk.Overflow.HIDDEN
        )
        click.connect(
            'clicked',
            lambda *_:self.library_game_activated(game),
        )

        overlay.set_child(
            click
        )
        # Paint the ring AFTER the picture; parent CSS shadows sit beneath children.
        ring=Gtk.Box(can_target=False, hexpand=True, vexpand=True)
        ring.add_css_class('gallery-artwork-ring')
        overlay.add_overlay(ring)
        overlay.set_measure_overlay(ring,False)
        fallback=label(
            game['name'],
            'poster-fallback',
        )
        # Missing art shows the name across the artwork. Fill the frame (a
        # centred label is allocated its tiny natural width and showed "…");
        # measure_overlay stays off, so the text never sizes the card.
        fallback.set_halign(
            Gtk.Align.FILL
        )
        fallback.set_valign(
            Gtk.Align.CENTER
        )
        fallback.set_xalign(0.5)
        fallback.set_justify(Gtk.Justification.CENTER)
        fallback.set_wrap(True)
        fallback.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        fallback.set_lines(3)
        fallback.set_width_chars(1)
        fallback.set_ellipsize(
            Pango.EllipsizeMode.END
        )

        overlay.add_overlay(
            fallback
        )
        overlay.set_measure_overlay(
            fallback,
            False,
        )
        check=Gtk.CheckButton(halign=Gtk.Align.END,valign=Gtk.Align.START);margins(check,7);check.set_tooltip_text('Select '+game['name']);check.connect('toggled',lambda *_:self.selection_changed())
        if view=='list':
            card.prepend(
                check
            )
            fallback.set_visible(
                False
            )
        else:
            overlay.add_overlay(
                check
            )
            overlay.set_measure_overlay(
                check,
                False,
            )
        # Installed-OS mark on the art, top-left: 22 px translucent square.
        os_badge=Gtk.Box(halign=Gtk.Align.START,valign=Gtk.Align.START,can_target=True,visible=False,spacing=7)
        os_badge.add_css_class('poster-os-badge');margins(os_badge,8)
        os_badge._icons=[Gtk.Image(pixel_size=12,halign=Gtk.Align.CENTER,valign=Gtk.Align.CENTER) for _ in range(2)]
        os_badge._icon=os_badge._icons[0]
        for image in os_badge._icons:os_badge.append(image)
        if view!='list':
            overlay.add_overlay(os_badge);overlay.set_measure_overlay(os_badge,False)
        badge=label('Unsupported' if game.get('blocked') else game.get('profile','Ready') if game.get('installed') else 'Ready','cover-badge');badge.set_halign(Gtk.Align.START);badge.set_valign(Gtk.Align.END);margins(badge,7)
        badge_mode={'NR Only':'nr-only','MFG Only':'mfg-only','NR + MFG':'nr-mfg'}.get(game.get('profile'))
        if badge_mode:
            badge=profile_label(badge_mode,badge.get_text());badge.add_css_class('cover-badge');badge.set_halign(Gtk.Align.START);badge.set_valign(Gtk.Align.END);margins(badge,7)
        badge.add_css_class('state-unavailable' if game.get('blocked') else 'state-nr' if game.get('profile')=='NR + MFG' else 'state-mfg' if game.get('installed') else 'state-ready')
        # The artwork stays clean: the feature profile lives in Details.
        text=Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=1,
            hexpand=True,
            vexpand=False if view!='list' else True,
            valign=Gtk.Align.START,
        );text.add_css_class('card-info');card.append(text)
        title=label(
            game['name'],
            'card-title',
        )

        # Center text vertically within the shared title area, never horizontally.
        title.set_wrap(True)
        title.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        title.set_lines(2)
        title.set_vexpand(True)
        title.set_valign(Gtk.Align.FILL)
        title.set_yalign(0.5)
        title.set_tooltip_text(game['name'])
        title.set_single_line_mode(
            False
        )
        title.set_width_chars(
            1
        )
        title.set_max_width_chars(
            1
        )
        title.set_ellipsize(
            Pango.EllipsizeMode.END
        )
        title.set_size_request(
            -1,
            -1,
        )
        title.set_hexpand(
            True
        )

        text.append(
            title
        )

        meta_row=Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=4,
            halign=Gtk.Align.FILL,
            valign=Gtk.Align.CENTER,
            hexpand=True,
        )
        meta_row.set_homogeneous(
            False
        )
        meta_row.add_css_class(
            'library-meta-row'
        )

        # One status pill (with the tiny OS mark) and a tested icon, as on Windows.
        meta=LibraryPill(
            kind='state',
        )
        meta.add_css_class(
            'library-status-pill'
        )
        meta.add_css_class(
            'library-source-pill'
        )
        meta.set_wrap(
            False
        )
        meta.set_lines(
            1
        )
        meta.set_single_line_mode(
            True
        )
        meta.set_ellipsize(
            Pango.EllipsizeMode.END
        )
        meta.set_width_chars(
            1
        )
        meta.set_max_width_chars(
            1
        )
        meta.set_hexpand(
            False
        )

        meta.set_halign(
            Gtk.Align.FILL
        )
        meta.set_xalign(
            0.5
        )

        test_meta=LibraryPill(
            kind='status',
        )
        test_meta.add_css_class(
            'library-test-pill'
        )
        test_meta.set_wrap(
            False
        )
        test_meta.set_lines(
            1
        )
        test_meta.set_single_line_mode(
            True
        )
        test_meta.set_ellipsize(
            Pango.EllipsizeMode.END
        )
        test_meta.set_width_chars(
            1
        )
        test_meta.set_max_width_chars(
            1
        )
        test_meta.set_hexpand(
            False
        )

        test_meta.set_halign(
            Gtk.Align.FILL
        )
        test_meta.set_xalign(
            0.5
        )

        meta_row.append(
            meta
        )
        meta_row.append(
            test_meta
        )

        footer=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=8,vexpand=False)
        footer.add_css_class('card-footer')
        footer.append(meta_row)
        text.append(footer)

        self.flow.insert(
            card,
            -1,
        )
        wrapper=card.get_parent()

        if view!='list':
            wrapper.set_size_request(
                width+4,
                total_height,
            )
            wrapper.set_halign(
                Gtk.Align.START
            )
            wrapper.set_valign(
                Gtk.Align.START
            )
            wrapper.set_hexpand(
                False
            )
            wrapper.set_vexpand(
                False
            )
        entry={
            'widget':card,
            'wrapper':wrapper,
            'overlay':overlay,
            'click':click,
            'text':text,
            'title':title,
            'badge':badge,
            'check':check,
            'picture':pic,
            'fallback':fallback,
            'meta':meta,
            'os_badge':os_badge,
            'test_meta':test_meta,
            'meta_row':meta_row,
            'data':game,
            'size':(width,height),
        };self.cards[game['game']]=entry;self.paint_card(entry)
        self.attach_game_context(card,lambda:entry['data'])
        self.attach_card_selection(entry)
    def paint_card(self,entry):
        game=entry['data']
        entry['check'].set_sensitive(not bool(game.get('blocked')))

        view=self.settings.get(
            'library_view',
            'posters',
        )

        if view in (
            'capsules',
            'list',
        ):
            path=self.wide_art_path(game)
        else:
            path=poster_art_path(game)
        if path:
            try:
                texture=Gdk.Texture.new_from_filename(path)
                entry['picture'].set_paintable(texture)
                entry['picture'].queue_resize()
                entry['fallback'].set_visible(False)
                if game.get('accent_class'):entry['widget'].remove_css_class(game['accent_class'])
                accent_path=accent_source(game) or path
                game['accent_class']=artwork_accent(accent_path,self.settings.get('game_accents',{}).get(game['game']),muted=bool(game.get('blocked')));entry['widget'].add_css_class(game['accent_class'])
            except Exception:entry['fallback'].set_visible(True)
        else:
            entry['picture'].set_paintable(None);entry['fallback'].set_visible(True)
        self.decorate_support_artwork(entry['overlay'],entry['picture'],game,path)
        state='Unsupported' if game.get('blocked') else 'Detected' if self.adoptable(game) else 'Installed' if game.get('installed') else 'Available'
        entry['meta'].set_text(state.upper())
        oses=overview_facts.installed_oses(game)
        on_art=bool(oses) and self.settings.get('library_view','posters')!='list'
        # Posters and capsules carry the marks on the art; List keeps them beside the status.
        entry['meta'].set_os(None if on_art else oses)
        badge=entry.get('os_badge')
        if badge is not None:
            badge.set_visible(on_art)
            if on_art:
                for image,name in zip(badge._icons,oses+[None,None]):
                    image.set_visible(name is not None)
                    if name is not None:image.set_from_icon_name('rtx-os-'+name+'-symbolic')
                badge.set_tooltip_text(overview_facts.os_tooltip(oses))
        for css in ('state-installed','state-available','state-unsupported','state-detected'):entry['meta'].remove_css_class(css)
        entry['meta'].add_css_class('state-'+state.lower())

        test_meta=entry.get(
            'test_meta'
        )

        if test_meta is not None:
            test_status=library_display_test_status(
                game
            )

            test_meta.set_text(
                test_status.upper()
            )

            for css_class in (
                'test-untested',
                'test-tested',
            ):
                test_meta.remove_css_class(
                    css_class
                )

            test_meta.add_css_class(
                'test-untested'
                if test_status.casefold()=='untested'
                else 'test-tested'
            )
            # Only a tested game carries the (icon-only) test badge.
            test_meta.set_visible(test_status.casefold() not in ('untested','n/a',''))
            test_meta.set_tooltip_text(test_status)
        entry['widget'].set_tooltip_text(game['name']+'\n'+(game.get('art_credit') or 'Artwork pending'))
    def filter_games(self):
        if not hasattr(
            self,
            'search'
        ):
            return

        if self.settings.get(
            'library_view',
            'posters',
        )=='list':
            self.list_filter.changed(
                Gtk.FilterChange.DIFFERENT
            )
            self._column_schedule_height_refresh()
            self._column_sync_selection_widgets()
            self._update_selection_summary()
            return

        text=self.search.get_text().casefold()

        for entry in self.cards.values():
            game=entry['data']

            # One rule for every view (game_matches_view, Windows LibraryScope).
            visible=self.game_matches_view(game)

            entry[
                'wrapper'
            ].set_visible(
                bool(
                    visible
                )
            )

        self.update_library_spacing()
        self.selection_changed()


    def select_all(self,active):
        # Select all takes every supported game in the current view
        # (filter + search); Clear empties the whole selection.
        if active:
            self.selected_game_ids={
                game['game']
                for game in self.games
                if not game.get('blocked') and self.game_matches_view(game)
            }
        else:
            self.selected_game_ids.clear()

        self._selection_syncing=True

        try:
            for game_id,entry in self.cards.items():
                check=entry.get(
                    'check'
                )

                if check is not None:
                    check.set_active(
                        game_id
                        in self.selected_game_ids
                    )
        finally:
            self._selection_syncing=False

        for game_id,entry in self.cards.items():
            method=entry['widget'].add_css_class if game_id in self.selected_game_ids else entry['widget'].remove_css_class
            method('selected')
            self.sync_card_check(entry)
        self._column_sync_selection_widgets()
        self._update_selection_summary()

    def attach_card_selection(self,entry):
        """The checkbox selects a game. The rest of the card opens its details."""
        card=entry['widget'];check=entry['check']
        click=Gtk.GestureClick(button=Gdk.BUTTON_PRIMARY)
        def released(_gesture,_count,x,y):
            target=card.pick(x,y,Gtk.PickFlags.DEFAULT)
            # The check and the artwork button handle their own clicks.
            while target is not None and target is not card:
                if target is check or isinstance(target,Gtk.Button):return
                target=target.get_parent()
            self.library_game_activated(entry['data'])
        click.connect('released',released)
        card.add_controller(click)
        self.sync_card_check(entry)

    def sync_card_check(self,entry):
        check=entry.get('check')
        if check is None:return
        check.set_visible(not entry['data'].get('blocked'))

    def library_game_activated(self,game):
        """A click on a game: its Details, or in presets mode, its presets review."""
        if getattr(self,'preset_selecting',False):
            self.apply_presets_to([game])
            return
        self.details(game)


    def selection_changed(self,*_):
        if getattr(
            self,
            '_selection_syncing',
            False,
        ):
            return

        if self.settings.get(
            'library_view',
            'posters',
        )!='list':
            self.selected_game_ids={
                game_id
                for game_id,entry in self.cards.items()
                if (
                    entry.get(
                        'check'
                    )
                    is not None
                    and not entry['data'].get('blocked')
                    and entry[
                        'check'
                    ].get_active()
                )
            }

            for game_id,entry in self.cards.items():
                if (
                    game_id
                    in self.selected_game_ids
                ):
                    entry[
                        'widget'
                    ].add_css_class(
                        'selected'
                    )
                else:
                    entry[
                        'widget'
                    ].remove_css_class(
                        'selected'
                    )

            for entry in self.cards.values():
                self.sync_card_check(entry)

        self._column_sync_selection_widgets()
        self._update_selection_summary()


    def fetch_media(self,refresh=False):
        if getattr(self,'art_loading',False):self.art_pending=True;return
        self.art_loading=True;self.cancel_art.clear();games=list(self.games);settings=dict(self.settings)
        def finished_art():
            self.art_loading=False
            if getattr(self,'art_pending',False):self.art_pending=False;self.fetch_media()
            return False
        def load():
            try:
                media=library_media.LibraryMedia(self.service.config,settings)
                for game in games:
                    if self.cancel_art.is_set():break
                    try:data=media.enrich(game,refresh)
                    except Exception:continue
                    GLib.idle_add(self.event,{'kind':'art','game':game['game'],'data':data})
            finally:GLib.idle_add(finished_art)
        threading.Thread(target=load,daemon=True).start()
    def details(self,game):
        d,b,f=self.open_panel(
            game['name'],
            width=920,
            height=700,
            resizable=True,
            embedded=not self.settings.get('separate_game_details',False),
        )
        self.detail_resize_source=0

        # Replace the generic dialog shell with a Settings-style
        # full-height sidebar and a cinematic main pane.
        detail_shell=d.get_child()
        detail_header=detail_shell.get_first_child()
        old_scroll=detail_header.get_next_sibling()
        detail_footer=old_scroll.get_next_sibling()

        old_scroll.set_child(None)
        detail_shell.remove(detail_footer)
        d.set_child(None)

        detail_root=Gtk.Box(
            hexpand=True,
            vexpand=True,
        )
        detail_root.add_css_class(
            'game-detail-root'
        )

        sidebar=Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            width_request=210,
            vexpand=True,
        )
        sidebar.add_css_class(
            'game-detail-sidebar'
        )

        sidebar_header=Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=2,
        )
        sidebar_header.add_css_class(
            'game-detail-sidebar-header'
        )
        sidebar_header.append(
            label(
                'Game Details',
                'title-2',
            )
        )

        sidebar.append(
            sidebar_header
        )

        nav=Gtk.ListBox(
            selection_mode=Gtk.SelectionMode.SINGLE,
            valign=Gtk.Align.START,
        )
        nav.add_css_class(
            'game-detail-nav'
        )
        sidebar.append(
            nav
        )

        main=Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            hexpand=True,
            vexpand=True,
        )
        main.add_css_class(
            'game-detail-main'
        )

        detail_root.append(
            sidebar
        )
        detail_root.append(
            main
        )

        d.set_child(
            detail_root
        )

        f=detail_footer
        f.add_css_class('detail-footer')
        f.add_css_class(
            'detail-footer'
        )

        if game.get('accent_class'):
            d.add_css_class(game['accent_class'])

        DETAIL_HERO_HEIGHT=280

        banner=Gtk.Overlay(
            hexpand=True,
            height_request=DETAIL_HERO_HEIGHT,
            vexpand=False,
        )
        banner.add_css_class('game-banner')
        banner.set_vexpand(False)
        banner.set_valign(Gtk.Align.START)
        banner.set_overflow(Gtk.Overflow.HIDDEN)
        banner.set_size_request(
            -1,
            DETAIL_HERO_HEIGHT,
        )
        detail_window_handle=Gtk.Box() if isinstance(d,EmbeddedDetails) else Gtk.WindowHandle()
        detail_window_handle.set_hexpand(
            True
        )
        if isinstance(d,EmbeddedDetails):
            detail_window_handle.append(banner)
        else:
            detail_window_handle.set_child(banner)

        main.append(
            detail_window_handle
        )

        image=HeroPicture(
            content_fit=Gtk.ContentFit.COVER,
            can_shrink=True,
            height_request=DETAIL_HERO_HEIGHT,
        )
        image.hero_height=DETAIL_HERO_HEIGHT
        image.set_vexpand(False)
        image.set_valign(Gtk.Align.START)
        image.set_size_request(
            -1,
            DETAIL_HERO_HEIGHT,
        )
        image.set_vexpand(
            False
        )
        if game.get('hero'):
            try:image.set_paintable(Gdk.Texture.new_from_filename(game['hero']))
            except Exception:pass
        banner.set_child(image);shade=Gtk.Box();shade.add_css_class('banner-shade');banner.add_overlay(shade)
        # Cover the picture's last pixel row so the hero meets the page seamlessly.
        edge=Gtk.Box(valign=Gtk.Align.END,can_target=False);edge.add_css_class('banner-edge');banner.add_overlay(edge)
        self.detail_game=game['game'];self.detail_dialog=d;self.detail_banner=image

        def detail_closed(*_):
            if getattr(self,'detail_dialog',None) is d:
                self.detail_dialog=None
                self.detail_game=None

            if getattr(self,'dialog',None) is d:
                self.dialog=None

        if isinstance(d,ResizablePanelWindow):
            d.connect(
                'destroy',
                detail_closed,
            )
        else:
            d.connect(
                'closed',
                detail_closed,
            )
        close=Gtk.Button(
            icon_name='window-close-symbolic',
            valign=Gtk.Align.CENTER,
            halign=Gtk.Align.END,
        )
        close.add_css_class(
            'game-detail-close'
        )
        close.set_tooltip_text(
            'Close'
        )

        close_state={
            'done':False,
        }

        def close_game_details(*_):
            if close_state['done']:
                return

            close_state['done']=True

            if getattr(
                self,
                'dialog',
                None,
            ) is d:
                self.dialog=None

            if getattr(
                self,
                'detail_dialog',
                None,
            ) is d:
                self.detail_dialog=None
                self.detail_game=None

            try:
                d.force_close()
            except Exception:
                try:
                    d.destroy()
                except Exception:
                    pass
        close.update_property(
            [Gtk.AccessibleProperty.LABEL],
            ['Close game details'],
        )

        close.connect(
            'clicked',
            close_game_details,
        )

        close_gesture=Gtk.GestureClick()
        close_gesture.set_button(
            1
        )
        close_gesture.set_propagation_phase(
            Gtk.PropagationPhase.CAPTURE
        )
        close_gesture.connect(
            'pressed',
            close_game_details,
        )
        close.add_controller(
            close_gesture
        )

        close_holder=Gtk.Box(
            halign=Gtk.Align.END,
            valign=Gtk.Align.START,
        )
        margins(
            close_holder,
            16,
        )
        close_holder.append(
            close
        )


        hero_light=False

        if game.get('hero'):
            hero_light=hero_title_background_is_light(
                game['hero']
            )

        banner.add_css_class(
            'hero-light'
            if hero_light
            else 'hero-dark'
        )

        if hero_light:
            close.add_css_class('light')
        # Anchor the poster and left-aligned text to the hero’s lower edge.
        identity=Gtk.Box(
            spacing=16,
            valign=Gtk.Align.END,
            halign=Gtk.Align.FILL,
            hexpand=True,
        )
        identity.set_margin_start(16)
        identity.set_margin_end(16)

        identity.set_margin_top(16)
        identity.set_margin_bottom(16)

        detail_poster_source=poster_art_path(game)

        if detail_poster_source:
            DETAIL_POSTER_WIDTH=104
            DETAIL_POSTER_HEIGHT=156
            DETAIL_POSTER_FRAME_WIDTH=110
            DETAIL_POSTER_FRAME_HEIGHT=162

            detail_poster=CoverPicture(
                content_fit=Gtk.ContentFit.COVER,
                can_shrink=True,
            )
            detail_poster.cover_width=DETAIL_POSTER_WIDTH
            detail_poster.cover_ratio=2/3
            detail_poster.set_size_request(
                DETAIL_POSTER_WIDTH,
                DETAIL_POSTER_HEIGHT,
            )
            detail_poster.add_css_class(
                'progress-poster'
            )
            detail_poster.set_overflow(
                Gtk.Overflow.HIDDEN
            )

            try:
                detail_poster.set_paintable(
                    Gdk.Texture.new_from_filename(
                        str(detail_poster_source)
                    )
                )
            except Exception:
                pass

            detail_poster_frame=Gtk.Frame(
                width_request=DETAIL_POSTER_FRAME_WIDTH,
                height_request=DETAIL_POSTER_FRAME_HEIGHT,
                halign=Gtk.Align.START,
                valign=Gtk.Align.END,
            )
            detail_poster_frame.add_css_class(
                'progress-poster-frame'
            )
            detail_poster_frame.set_overflow(
                Gtk.Overflow.VISIBLE
            )
            detail_poster_frame.set_child(
                detail_poster
            )

            identity.append(
                detail_poster_frame
            )

        heading=Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=4,
            valign=Gtk.Align.END,
            hexpand=True,
        )

        # Feature/status tag ABOVE the game name.
        # Windows GamePage StatusBadge wording.
        feeder=game.get('runtime_provider')=='feeder' or (game.get('install_provider')=='feeder' and game.get('feeder_available'))
        mode_name=(
            'Installed · Adoption available' if self.adoptable(game) else
            'Installed · Offline only' if game.get('offline_only') else
            'Unsupported' if game.get('blocked') else
            ('Feeder NR' if game.get('installed') else 'Available · Feeder NR') if feeder else
            'Installed on Windows' if game.get('installed') and game.get('installed_on')=='windows' else
            game.get('profile') if game.get('installed')
            else 'Ready for Features'
        )

        status=label(
            mode_name or 'Ready for Features',
            'cover-badge',
        )
        if game.get('blocked'):status.add_css_class('unsupported-badge')
        status.set_halign(
            Gtk.Align.START
        )
        heading.append(
            status
        )

        detail_title_text=str(
            game['name']
        ).strip()

        detail_title=label(
            detail_title_text,
            'game-banner-title',
        )

        # Game Details titles are never ellipsized.
        # Longer names wrap naturally and step down in font size.
        detail_title.set_wrap(
            True
        )
        # Whole words only: WORD_CHAR let a squeezed hero split "Cyberp-unk".
        detail_title.set_wrap_mode(
            Pango.WrapMode.WORD
        )
        detail_title.set_single_line_mode(
            False
        )
        detail_title.set_lines(
            -1
        )
        detail_title.set_ellipsize(
            Pango.EllipsizeMode.NONE
        )
        detail_title.set_width_chars(
            1
        )
        detail_title.set_max_width_chars(
            42
        )
        detail_title.set_hexpand(
            True
        )
        detail_title.set_halign(
            Gtk.Align.FILL
        )

        title_length=len(
            detail_title_text
        )

        longest_word=max(
            (
                len(word)
                for word in detail_title_text.split()
            ),
            default=0,
        )

        if (
            title_length >= 52
            or longest_word >= 24
        ):
            detail_title.add_css_class(
                'detail-title-xs'
            )

        elif (
            title_length >= 40
            or longest_word >= 20
        ):
            detail_title.add_css_class(
                'detail-title-sm'
            )

        elif (
            title_length >= 28
            or longest_word >= 16
        ):
            detail_title.add_css_class(
                'detail-title-md'
            )

        heading.append(
            detail_title
        )

        meta_parts=[
            str(value)
            for value in (
                game.get('developers'),
                game.get('release'),
            )
            if value
        ]

        metadata_line=Gtk.Box(spacing=8,halign=Gtk.Align.FILL)
        heading.append(metadata_line)
        if meta_parts:
            meta=label(
                ' · '.join(meta_parts),
                'game-detail-meta',
            )
            meta.set_max_width_chars(32)
            meta.set_width_chars(1)
            meta.set_wrap(False)
            meta.set_single_line_mode(True)
            meta.set_tooltip_text(' · '.join(meta_parts))
            meta.set_ellipsize(
                Pango.EllipsizeMode.END
            )
            metadata_line.append(meta)

        source_badge=LibraryPill(kind='source')
        source_badge.add_css_class('library-source-pill')
        source_badge.set_fixed_width(108)
        source_badge.set_text('STEAM' if game.get('source')=='Steam' else 'NON-STEAM')
        test_badge=LibraryPill(kind='status')
        test_badge.add_css_class('library-test-pill')
        test_badge.set_fixed_width(108)
        test_status=library_display_test_status(game)
        test_badge.set_text(test_status.upper())
        test_badge.add_css_class('test-untested' if test_status.casefold()=='untested' else 'test-tested')
        metadata_line.append(source_badge)
        for installed_on in overview_facts.installed_oses(game):
            # Windows GamePage OsBadge: between the source and tested pills; one per OS it is set up for.
            os_badge=LibraryPill(kind='source')
            os_badge.add_css_class('library-source-pill')
            os_badge.set_fixed_width(108)
            os_badge.set_text(installed_on.upper())
            os_badge.set_tooltip_text(overview_facts.os_tooltip(overview_facts.installed_oses(game)))
            metadata_line.append(os_badge)
        metadata_line.append(test_badge)


        summary=label(game.get('description') or '', 'game-detail-summary')
        summary.set_tooltip_text(game.get('description') or '')
        summary.set_lines(2)
        summary.set_max_width_chars(54)
        summary.set_ellipsize(Pango.EllipsizeMode.END)
        summary.set_size_request(-1,34)
        heading.append(summary)

        identity.append(
            heading
        )
        # Windows GamePage HeroActions: Install (game accent), Restore, Bug Report, More.
        # Wraps instead of running off a narrow details window (Adw ≥ 1.7).
        hero_actions=Adw.WrapBox(child_spacing=8,line_spacing=8,align=1.0,valign=Gtk.Align.END,halign=Gtk.Align.END)
        hero_actions.add_css_class('detail-hero-actions')
        install_label,feature_op=self.game_feature_action(game)
        hero_install=icon_button(install_label,'folder-download-symbolic',lambda *_:self.launch_action(feature_op,targets=[game]),'hero-install')
        # Same rule as the Installation rows below (demo reviews never write).
        hero_install.set_sensitive((feature_op=='update' or not game.get('blocked')) and not self.busy and bool(self.hardware_info and self.hardware_info['ready']))
        hero_restore=icon_button('Restore Original Files','edit-undo-symbolic',lambda *_:self.launch_action('uninstall',targets=[game]),'hero-restore')
        hero_restore.set_sensitive(bool(game.get('installed')) and not self.busy)
        hero_report=icon_button('Bug Report','dialog-warning-symbolic',lambda *_:self.prepare_beta_reports([game]),'hero-report')
        hero_report.set_tooltip_text('Report a problem with this game');hero_report.set_sensitive(not self.options.demo)
        more=Gio.Menu()
        location=Gio.Menu()
        steam=game.get('source')=='Steam' and str(game.get('appid','')).isdigit() and not game.get('offline_only')
        if steam:location.append('Launch in Steam','win.detail-launch-steam')
        location.append('Open Folder','win.detail-open-folder')
        location.append('Copy game location','win.detail-copy-location')
        more.append_section(None,location)
        settings=Gio.Menu()
        settings.append('Overlay settings','win.detail-overlay-settings')
        settings.append('Update DLSS','win.detail-update-dlss')
        if feature_op=='update':settings.append(action_labels.REPAIR,'win.detail-repair-features')
        if self.adoptable(game):settings.append('Adopt with rtxForge','win.detail-adopt')
        more.append_section(None,settings)
        danger=Gio.Menu();danger.append('Remove from library','win.detail-remove');more.append_section(None,danger)
        hero_more=Gtk.MenuButton(icon_name='view-more-horizontal-symbolic',menu_model=more,valign=Gtk.Align.CENTER)
        hero_more.set_tooltip_text('More options');hero_more.update_property([Gtk.AccessibleProperty.LABEL],['More options'])
        def open_overlay(*_):
            pages.set_visible_child_name('Features')
            overlay.set_expanded(True)
        for name,callback in (('detail-launch-steam',lambda *_:self.play_game(game)),
                              ('detail-copy-location',lambda *_:(self.get_clipboard().set(str(game['game'])),self.toast('Location copied.'))),
                              ('detail-overlay-settings',open_overlay),
                              ('detail-update-dlss',lambda *_:self.update_dlss_games([game])),
                              ('detail-repair-features',lambda *_:self.launch_action('repair',targets=[game])),
                              ('detail-adopt',lambda *_:self.choose_adoption([game])),
                              ('detail-open-folder',lambda *_:Gio.AppInfo.launch_default_for_uri(Path(game['game']).as_uri(),None)),
                              ('detail-remove',lambda *_:self.confirm_remove_game(game))):
            self.remove_action(name)
            action=Gio.SimpleAction.new(name,None);action.connect('activate',callback);self.add_action(action)
            if name in ('detail-launch-steam','detail-open-folder','detail-repair-features'):
                action.set_enabled(not self.options.demo)
        for widget in (hero_install,hero_restore,hero_report,hero_more):hero_actions.append(widget)
        identity.append(hero_actions)
        # Windows GamePage: below 980 px the actions drop under the text, left-aligned.
        self.detail_hero_layout=(identity,heading,hero_actions)
        self._detail_narrow=None
        GLib.idle_add(self._header_density)
        # Windows GamePage drops the actions under the title on narrow pages.
        # Follow the hero's own width: details open in the window, in a
        # dialog or in a Game Mode panel, and only this width is common.
        def fit_hero_actions(widget,_clock):
            if widget.get_width()<=0:return True
            narrow=widget.get_width()<860
            if narrow!=getattr(widget,'_narrow',None):
                widget._narrow=narrow
                hero_actions.get_parent().remove(hero_actions)
                (heading if narrow else identity).append(hero_actions)
                hero_actions.set_halign(Gtk.Align.START if narrow else Gtk.Align.END)
                hero_actions.set_align(0.0 if narrow else 1.0)
                hero_actions.set_margin_top(12 if narrow else 0)
            return True
        identity.add_tick_callback(fit_hero_actions)

        banner.add_overlay(
            identity
        )


        # Add close control last so no hero overlay can intercept it.
        if not isinstance(d,EmbeddedDetails):
            banner.add_overlay(close_holder)
        # Adw.ViewStack so the inline Details view can use libadwaita's native
        # Adw.InlineViewSwitcher (the GTK equivalent of the Windows pivot).
        pages=Adw.ViewStack(hexpand=True,enable_transitions=True)
        pages.set_vhomogeneous(
            False
        )

        detail_content_scroll=Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            vscrollbar_policy=Gtk.PolicyType.NEVER,
            hexpand=True,
            vexpand=True,
        )
        detail_content_scroll.set_child(
            pages
        )

        main.append(
            detail_content_scroll
        )

        content={}

        # One stable Settings-style footer. Only its actions change.
        clear(f)

        f.set_halign(
            Gtk.Align.FILL
        )
        f.set_margin_top(0)
        f.set_margin_bottom(0)
        f.set_margin_start(0)
        f.set_margin_end(0)

        detail_action_stack=Gtk.Stack(
            hexpand=True,
            transition_type=Gtk.StackTransitionType.CROSSFADE,
            transition_duration=120,
        )

        detail_action_rows={}

        for action_page in (
            'Overview',
            'Features',
            'DLSS Files',
            'Tools',
            'Appearance',
            'Notes',
        ):
            action_row=Gtk.Box(
                spacing=7,
                hexpand=True,
                halign=Gtk.Align.END,
                valign=Gtk.Align.CENTER,
            )

            action_row.add_css_class(
                'detail-footer-actions'
            )

            detail_action_rows[action_page]=action_row

            detail_action_stack.add_named(
                action_row,
                action_page,
            )

        f.append(
            detail_action_stack
        )

        detail_icons={
            'Overview':'dialog-information-symbolic',
            'Features':'applications-system-symbolic',
            'DLSS Files':'folder-symbolic',
            'Tools':'preferences-system-symbolic',
            'Notes':'document-edit-symbolic',
            'Appearance':'applications-graphics-symbolic',
        }

        for name in (
            'Overview',
            'Features',
            'DLSS Files',
            'Tools',
            'Appearance',
            'Notes',
        ):
            page=Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=16,
            )
            margins(
                page,
                16,
            )
            page.set_vexpand(
                False
            )

            content[name]=page

            pages.add_titled(
                page,
                name,
                'Presets' if name=='Features' else name,
            )

            nav_row=Gtk.ListBoxRow()
            nav_row.page_name=name

            nav_line=Gtk.Box(
                spacing=11,
                valign=Gtk.Align.CENTER,
            )
            nav_line.append(
                Gtk.Image.new_from_icon_name(
                    detail_icons[name]
                )
            )
            nav_line.append(
                label(name)
            )

            nav_row.set_child(
                nav_line
            )
            nav.append(
                nav_row
            )

        def detail_nav_selected(_nav,row):
            if row is None:
                return

            pages.set_visible_child_name(
                row.page_name
            )

            detail_action_stack.set_visible_child_name(
                row.page_name
            )

        nav.connect(
            'row-selected',
            detail_nav_selected,
        )

        self.detail_nav=nav
        def sync_detail_page(*_):
            name=pages.get_visible_child_name()
            for index in range(len(content)):
                candidate=nav.get_row_at_index(index)
                if candidate.page_name==name and nav.get_selected_row() is not candidate:
                    nav.select_row(candidate)
                    break
            detail_action_stack.set_visible_child_name(name)
            detail_content_scroll.get_vadjustment().set_value(0)
        pages.connect('notify::visible-child-name',sync_detail_page)

        first_detail_row=nav.get_row_at_index(
            0
        )

        if first_detail_row is not None:
            nav.select_row(
                first_detail_row
            )

        # Footer belongs to the cinematic/main side, not the sidebar.
        main.append(
            f
        )

        detail_scroll=detail_content_scroll
        self.detail_scroll=detail_content_scroll
        detail_scroll.set_policy(
            Gtk.PolicyType.NEVER,
            Gtk.PolicyType.AUTOMATIC,
        )

        def fit_detail_page(*_):
            # Sidebar navigation must not reshape the dialog or hero.
            return False

        if isinstance(d,EmbeddedDetails):
            sidebar.set_visible(False)
            # Windows GamePage pivot, built on libadwaita's native inline switcher:
            # flat text tabs, left-aligned, the selected one in the game's accent.
            tabs=Adw.InlineViewSwitcher(stack=pages,halign=Gtk.Align.START,display_mode=Adw.InlineViewSwitcherDisplayMode.LABELS,homogeneous=False)
            tabs.add_css_class('flat');tabs.add_css_class('detail-tabs')
            if game.get('accent_class'):tabs.add_css_class(game['accent_class'])
            tab_scroll=Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.EXTERNAL,vscrollbar_policy=Gtk.PolicyType.NEVER,propagate_natural_height=True)
            tab_scroll.set_child(tabs);tab_scroll.add_css_class('detail-tab-bar')
            main.insert_child_after(tab_scroll,detail_window_handle)
        self.detail_pages=pages
        self.detail_fit_page=fit_detail_page
        self.populate_tools(content['Tools'],game)
        overview=content['Overview']
        if game.get('blocked'):overview.append(self.unsupported_notice(game))
        overview.append(self.overview_facts(game))
        features=content['Features'];installed=game.get('installed',False)
        overlay=Gtk.Expander(label='Overlay',hexpand=True)
        overlay.add_css_class('presets-header')
        overlay.set_child(self.game_overlay_card(game));features.append(overlay)
        if installed:
            # Same wording as Game Mode's Features section.
            features.append(label('Saved: '+(game.get('profile') or 'Configured')+'. The rendered effect still needs an in-game check.','dim-label'))
        tuning,widgets=self.tuning_controls(game)
        presets=Gtk.Expander(label='Presets',expanded=False)
        presets.add_css_class('presets-header')
        presets_body=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=16)
        presets_body.set_margin_top(16)
        presets.set_child(presets_body)
        features.append(presets)
        presets_body.append(label('Tuning values for this game. Reset restores your library presets. Apply saves them for this game.','dim-label'))
        presets_body.append(tuning)
        preset_reset=button('Reset',lambda *_:self.launch_action('reset',targets=[game]))
        preset_reset.set_halign(Gtk.Align.END)
        preset_actions=Gtk.Box(spacing=8,halign=Gtk.Align.END)
        preset_actions.append(preset_reset)
        mode=game.get('feature_mode') or {'NR Only':'nr-only','MFG Only':'mfg-only'}.get(game.get('profile'),'nr-mfg')
        for key,w in widgets.items():w.set_sensitive(installed and not ('feature_controls' in widgets and key in ('nr_strength','sharpening_strength')) and not (key=='nr_strength' and mode=='mfg-only') and not (key=='mfg_multiplier' and mode=='nr-only'))
        apply=button(
            'Apply',
            lambda *_:self.launch_action(
                'reset',
                targets=[game],
                visual_settings=self.tuning_values(widgets),
            ),
            'suggested-action',
        )
        apply.set_valign(
            Gtk.Align.CENTER
        )
        unknown_presets=[key for key in widgets if game.get(key) is None and widgets[key].get_sensitive()
                         and not (key=='feature_controls' and widgets[key].legacy)]
        if installed and unknown_presets:
            presets_body.append(label('Custom or unreadable preset values found. Reset explicitly to library defaults before editing; existing values are preserved.','dim-label'))
        preset_actions.append(apply)
        detail_action_rows['Features'].append(preset_actions)
        def changed(*_):apply.set_sensitive(installed and not unknown_presets and self.tuning_differs(widgets,game))
        for key,w in widgets.items():w.connect('changed' if key=='mfg_multiplier' else 'value-changed',changed)
        changed();self.detail_tuning_widgets=widgets;self.detail_apply_settings=apply
        if game.get('runtime_provider')=='vulkan-native':
            tuning.set_sensitive(False);preset_actions.set_sensitive(False)
            presets_body.append(label('Adjust Vulkan NR and MFG in the running game’s rtxForge overlay. The OptiScaler preset editor does not apply to this package.','dim-label'))
        if self.adoptable(game):
            adoption=Adw.PreferencesGroup(title='Existing Setup',description='rtxForge found NR or MFG files it didn\u2019t install.')
            item=row('Adopt Existing Setup','Keep it as is, or back it up and reinstall a clean copy. Restore returns to before Adoption.')
            action=button('Adopt…',lambda *_:self.choose_adoption([game]),'suggested-action');action.set_valign(Gtk.Align.CENTER)
            item.add_suffix(action);adoption.add(item);features.append(adoption)
        maintenance=Adw.PreferencesGroup(
            title='Installation'
        )
        features.append(
            maintenance
        )

        for title,subtitle,op in [
            (
                install_label,
                'Review updates for the installed package and keep your presets.'
                if feature_op=='update' else 'Review the selected feature package.',
                feature_op,
            ),
            (
                'Restore Original Files',
                'Restore the original files.',
                'uninstall',
            ),
        ]:
            maintenance_row=row(title,subtitle)
            maintenance.add(maintenance_row)

            action=button(
                ('Update' if op=='update' else 'Adapt' if install_label==action_labels.ADAPT else 'Install')
                if op!='uninstall' else 'Restore',
                lambda _,o=op:self.launch_action(
                    o,
                    targets=[game],
                ),
            )

            action.set_valign(
                Gtk.Align.CENTER
            )

            action.set_sensitive(
                not self.busy and (
                installed
                if op in (
                    'reset',
                    'uninstall',
                )
                else (
                    (op=='update' or not game.get('blocked'))
                    and bool(
                        self.hardware_info
                        and self.hardware_info['ready']
                    )
                )
            ))

            if op=='uninstall':
                action.add_css_class(
                    'destructive-action'
                )

            maintenance_row.add_suffix(action)
        file_page=content['DLSS Files']
        inventory=Adw.PreferencesGroup(title='Installed DLSS Files',description='Updater backups are previous copies, not proof of the version currently shipped by the game.')
        inventory_status=row('Checking files…','No files are changed by opening this tab.')
        inventory.add(inventory_status)
        file_page.append(inventory)
        files=Adw.PreferencesGroup(title='File Management')
        file_page.append(files)
        file_buttons={}
        for title,subtitle,caption,restore in (
            ('Update files','Update older supported files, keeping backups.','Update Files',False),
            ('Restore original files','Restore the latest DLSS backup for this game.','Restore Files',True),
        ):
            item=row(title,subtitle)
            action=button(caption,lambda _,restore=restore:self.manage_dlss_files(game,restore))
            action.set_valign(Gtk.Align.CENTER)
            action.set_sensitive(False)
            if restore:
                item.add_suffix(action)
                files.add(item)
            else:
                action.set_label('Update All')
                action.set_tooltip_text('Update all older DLSS files for this game')
                action.add_css_class('suggested-action')
                detail_action_rows['DLSS Files'].append(action)
            file_buttons[restore]=action
        replace_row=row('Replace with verified copies','Also checks same-version files. Identical files are skipped; changed files are backed up.')
        replace_button=button('Replace Files',lambda *_:self.manage_dlss_files(game,replace_same=True))
        replace_button.set_valign(Gtk.Align.CENTER)
        replace_button.set_sensitive(False)
        replace_row.add_suffix(replace_button)
        files.add(replace_row)
        loaded={'value':False}
        def show_inventory(result):
            if self.detail_dialog is not d:return
            import runtime_updates
            found,backups=result
            inventory.remove(inventory_status)
            if found['blocked']:
                blocked=row('File management unavailable',user_messages.friendly_error(found['blocked']))
                blocked.add_suffix(self.details_button(found['blocked']))
                inventory.add(blocked)
            elif not found['files']:
                inventory.add(row('No supported DLSS files','No separate DLSS files were found outside the installed feature stack.'))
            if found['files']:
                tiles=Adw.WrapBox(child_spacing=12,line_spacing=12,hexpand=True)
                components={}
                for item in found['files']:
                    components.setdefault(item['title'],{})[Path(item['path']).name+' · '+item['current']]=None
                for title,copies in components.items():
                    card=Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
                    card.add_css_class('boxed-list');card.set_size_request(245,-1)
                    card.append(Adw.ActionRow(title=title,subtitle='\n'.join(copies)))
                    tiles.append(card)
                inventory.add(Adw.PreferencesRow(child=tiles))
            file_buttons[False].set_sensitive(any(item.get('before') for item in found['files']) and not found['blocked'])
            replace_button.set_sensitive(any(item.get('before') for item in found['files']) and not found['blocked'])
            file_buttons[True].set_sensitive(bool(backups))
            if backups:
                files.add(row('Latest backup',backups[0]['date']))
        def load_inventory(*_):
            if self.detail_dialog is not d:return False
            if pages.get_visible_child_name()!='DLSS Files' or loaded['value']:return False
            if self.options.demo:
                inventory_status.set_title('Preview mode')
                inventory_status.set_subtitle('File versions appear here for your installed games. Game writes are disabled.')
                loaded['value']=True
                return False
            if self.busy:
                GLib.timeout_add(200,load_inventory)
                return False
            import runtime_updates
            loaded['value']=True
            self.start('Checking native DLSS files',lambda:(
                runtime_updates.display_inventory(self.service.config,game),
                runtime_updates.game_recoveries(self.service.config,game['game'])),show_inventory)
            return False
        pages.connect('notify::visible-child-name',load_inventory)

        # Overview › Testing: the result, a logged test session and a bug report. Notes holds only your notes.
        record=game.get('test_record',{'status':'Untested','notes':''})
        def save_record(toast,**changes):
            current=dict(game.get('test_record') or record);current.update(changes)
            if not self.options.demo:game_notes.save(self.service.config,game['game'],current)
            game['test_record']=current;self.toast(toast)
        testing=Adw.PreferencesGroup(title='Testing',description='How this game runs with rtxForge. Something wrong? Send a bug report.')
        overview.append(testing)
        choice=safe_dropdown(list(game_notes.STATES));choice.set_selected(list(game_notes.STATES).index(record.get('status','Untested')));choice.set_valign(Gtk.Align.CENTER)
        choice.set_sensitive(not self.options.demo)
        choice.connect('notify::selected',lambda widget,*_:list(game_notes.STATES)[widget.get_selected()]!=(game.get('test_record') or record).get('status','Untested')
                       and save_record('Test result saved',status=list(game_notes.STATES)[widget.get_selected()]))
        item=row('Test result','Bench keeps this game out of bulk installs and repairs.');item.add_suffix(choice);testing.add(item)
        active=bool(record.get('active'))
        if active and not self.options.demo:
            def resume_test():
                import functional_test
                probe=functional_test.linux_probe(self.service.config,getattr(self,'overlay_host',None))
                functional_test.resume(self.service.config,game,record['active'],probe)
            threading.Thread(target=resume_test,daemon=True,name='resume-functional-test').start()
        test=button('Finish Test' if active else 'Start Test',lambda *_:self.record_test(game,active))
        test.set_sensitive(not self.options.demo);test.set_valign(Gtk.Align.CENTER)
        report=icon_button('Bug Report','dialog-warning-symbolic',lambda *_:self.prepare_beta_reports([game]),'overview-report')
        report.set_valign(Gtk.Align.CENTER)
        item=row('Test running' if active else 'Test session',
                 'Play, then finish the test here to capture its logs.' if active else 'Start a test, play the game, then finish it to capture logs for a bug report.')
        item.add_suffix(test);item.add_suffix(report);testing.add(item)
        # Validate reads this game's logs for proof NR or MFG ran; with proof it becomes Confirm.
        validation=(game.get('test_record') or record).get('validation') or {}
        found=validation.get('found') or []
        if found and (game.get('test_record') or record).get('status')!='Working':
            def confirm(*_):
                save_record('Marked as working',status='Working')
                if self.options.demo:return
                try:
                    import compat_list
                    shared=compat_list.share(game,game['test_record'],compat_list.package_label(validation.get('route') or ''),self.service.hardware(),compat_list.version())
                    Gio.AppInfo.launch_default_for_uri(shared['url'],None)
                except (OSError,ValueError,KeyError,GLib.Error) as error:self.toast('Sharing could not open: '+str(error))
                if self.detail_game==game['game'] and self.dialog is self.detail_dialog:self.details(game)
            item=row('Detected in this game\'s logs',f"We detected {' and '.join(found)} running in this game's logs. If that's right and it ran well, press Confirm to share your compatibility.")
            action=button('Confirm',confirm);action.set_valign(Gtk.Align.CENTER);action.set_sensitive(not self.options.demo)
        else:
            def validate(*_):
                def work():
                    import log_validation
                    try:updated=log_validation.validate(self.service.config,game);error=None
                    except (OSError,ValueError,KeyError) as exc:updated,error=None,str(exc)
                    def done():
                        if error:self.toast('Validate: '+error);return False
                        game['test_record']=updated;found=(updated.get('validation') or {}).get('found') or []
                        self.toast(f"Found {' and '.join(found)} running in the logs." if found else 'No proof of NR or MFG in the logs yet.')
                        if self.detail_game==game['game'] and self.dialog is self.detail_dialog:self.details(game)
                        return False
                    GLib.idle_add(done)
                threading.Thread(target=work,daemon=True,name='validate-logs').start()
            when=validation.get('checked')
            detail=('Install features first, then play with them on.' if not game.get('installed')
                    else f"Confirmed. The logs show {' and '.join(found)} running." if found
                    else datetime.datetime.fromtimestamp(when).strftime('Checked %x %H:%M: no proof of NR or MFG in the logs yet. Play with them on, then validate again.') if when
                    else 'Check this game\'s logs for proof that NR or MFG ran.')
            item=row('Validate from logs',detail)
            action=button('Validate',validate);action.set_valign(Gtk.Align.CENTER)
            action.set_sensitive(not self.options.demo and bool(game.get('installed')))
        item.add_suffix(action);testing.add(item)
        latest=game_notes.latest_test(record)
        if latest:
            item=row('Latest functional test','Suggested: '+latest['suggestion']+'. You choose the result.' if latest.get('suggestion') else 'Some checks need more evidence. Review the suggested fixes.')
            item.add_suffix(button('View results',lambda *_:self.show_functional_test(game)));testing.add(item)
        notes_page=content['Notes']
        group=Adw.PreferencesGroup(title='Your Notes',description='Kept with this game in rtxForge. Included in bug reports when you choose.');notes_page.append(group)
        notes=Gtk.TextView(
            wrap_mode=Gtk.WrapMode.WORD_CHAR,
            height_request=82,
        )
        notes.add_css_class('game-notes')
        notes.get_buffer().set_text(
            record.get('notes','')
        )
        notes_page.append(
            notes
        )
        def save_notes(*_):
            buf=notes.get_buffer();save_record('Notes saved',notes=buf.get_text(buf.get_start_iter(),buf.get_end_iter(),True))
        save_notes_button=button(
            'Save Notes',
            save_notes,
            'suggested-action',
        )
        detail_action_rows['Notes'].append(
            save_notes_button
        )
        appearance=content['Appearance']
        appearance.append(self.artwork_preferences(game))

        accent_group=Adw.PreferencesGroup(
            title='Accent Color',
            description='Pick any color directly from this game’s poster.',
        )
        appearance.append(accent_group)

        current_accent=(
            self.settings
            .get('game_accents',{})
            .get(game['game'])
        )

        accent_row=row(
            'Game Accent',
            (
                'Custom · '+current_accent.upper()
                if current_accent
                else 'Artwork-derived'
            ),
        )

        swatch=Gtk.DrawingArea(width_request=32,height_request=32,valign=Gtk.Align.CENTER)
        def draw_swatch(_area,cr,width,height):
            color=self.settings.get('game_accents',{}).get(game['game']) or ('#'+game.get('accent_class','art-76b900').removeprefix('art-'))
            rgba=Gdk.RGBA()
            if not rgba.parse(color):rgba.parse('#76b900')
            cr.set_source_rgba(rgba.red,rgba.green,rgba.blue,1)
            cr.arc(width/2,height/2,min(width,height)/2-2,0,6.283185)
            cr.fill()
        swatch.set_draw_func(draw_swatch)
        accent_row.add_suffix(swatch)
        accent_group.add(accent_row)

        def set_color(color):
            self.settings.setdefault(
                'game_accents',
                {},
            )[game['game']]=color

            if not self.options.demo:
                library_media.save_settings(
                    self.service.config,
                    self.settings,
                )

            old=game.get('accent_class')

            if old:
                d.remove_css_class(old)

                entry=self.cards.get(
                    game['game']
                )

                if entry:
                    entry['widget'].remove_css_class(
                        old
                    )

            source=(
                game.get('poster')
                or game.get('capsule')
                or game.get('hero')
            )

            if not source:
                self.toast(
                    'No artwork is available for this game.'
                )
                return

            game['accent_class']=artwork_accent(
                source,
                color,
            )

            d.add_css_class(
                game['accent_class']
            )

            accent_row.set_subtitle(
                'Custom · '+color.upper()
            )
            swatch.queue_draw()

            entry=self.cards.get(
                game['game']
            )

            if entry:
                self.paint_card(entry)

            if hasattr(
                self,
                '_column_refresh_game'
            ):
                self._column_refresh_game(
                    game
                )

        def pick_accent_from_poster(*_):
            source=(
                game.get('poster')
                or game.get('capsule')
                or game.get('hero')
            )

            if not source:
                self.toast(
                    'No poster artwork is available.'
                )
                return

            try:
                pix=GdkPixbuf.Pixbuf.new_from_file(
                    str(source)
                )

                texture=Gdk.Texture.new_from_filename(
                    str(source)
                )

            except Exception as ex:
                self.toast(
                    'Could not open this game’s artwork.'
                )
                self.log.append(
                    str(ex)
                )
                return

            old_picker=getattr(
                self,
                'accent_picker_window',
                None,
            )

            if old_picker is not None:
                try:
                    old_picker.close()
                except Exception:
                    pass

            sw=max(1,pix.get_width())
            sh=max(1,pix.get_height())

            max_w=380
            max_h=560

            scale=min(
                max_w/sw,
                max_h/sh,
            )

            display_w=max(
                220,
                round(sw*scale),
            )

            display_h=max(
                300,
                round(sh*scale),
            )

            # Real top-level modal window owned by Game Details.
            # It stays above Game Details and is movable by its HeaderBar.
            picker=Adw.Window(
                application=self.get_application(),
                transient_for=self if isinstance(d,EmbeddedDetails) else d,
                modal=True,
                title='Pick Accent Color',
                default_width=display_w+52,
                default_height=display_h+300,
                resizable=False,
            )

            picker.set_destroy_with_parent(
                True
            )

            self.accent_picker_window=picker

            root=Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
            )

            picker.set_content(
                root
            )

            header=Adw.HeaderBar()

            header.set_title_widget(
                Adw.WindowTitle(
                    title='Pick Accent Color',
                )
            )

            root.append(
                header
            )

            shell=Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=12,
            )

            margins(
                shell,
                18,
            )

            root.append(
                shell
            )

            instructions=label(
                'Choose a pixel to preview it as this game’s accent.',
                'dim-label',
            )

            instructions.set_halign(
                Gtk.Align.CENTER
            )

            instructions.set_xalign(
                0.5
            )

            shell.append(
                instructions
            )

            current_class=str(
                game.get(
                    'accent_class',
                    '',
                )
            )

            initial_color=current_accent

            if (
                not initial_color
                and current_class.startswith('art-')
                and len(current_class)==10
            ):
                initial_color=(
                    '#'
                    + current_class[4:]
                )

            if not initial_color:
                initial_color='#76b900'

            pending={
                'color':initial_color,
            }

            preview_label=label(
                initial_color.upper(),
                'dim-label',
            )

            preview_label.set_halign(
                Gtk.Align.CENTER
            )

            preview_label.set_xalign(
                0.5
            )

            frame=Gtk.Box(
                halign=Gtk.Align.CENTER,
                valign=Gtk.Align.CENTER,
            )

            frame.add_css_class(
                'accent-picker-art-frame'
            )

            clip=Gtk.Box()

            clip.add_css_class(
                'accent-picker-art-clip'
            )

            clip.set_overflow(
                Gtk.Overflow.HIDDEN
            )

            frame.append(
                clip
            )

            poster=Gtk.Picture(
                paintable=texture,
                content_fit=Gtk.ContentFit.FILL,
                can_shrink=True,
                width_request=display_w,
                height_request=display_h,
            )

            poster.set_halign(
                Gtk.Align.CENTER
            )

            poster.set_valign(
                Gtk.Align.CENTER
            )

            # The poster sits under a loupe that magnifies the pixels around
            # the pointer, so a single pixel can be picked precisely.
            stage=Gtk.Overlay()
            stage.set_child(poster)
            clip.append(
                stage
            )
            LOUPE_PIXELS=11
            LOUPE_CELL=9
            loupe=Gtk.DrawingArea(
                width_request=LOUPE_PIXELS*LOUPE_CELL,
                height_request=LOUPE_PIXELS*LOUPE_CELL,
                halign=Gtk.Align.START,
                valign=Gtk.Align.START,
                can_target=False,
                visible=False,
            )
            loupe.add_css_class('accent-loupe')
            stage.add_overlay(loupe)
            stage.set_measure_overlay(loupe,False)
            pointer={'x':0,'y':0}

            def source_pixel(x,y):
                width=max(1,poster.get_width());height=max(1,poster.get_height())
                return (min(sw-1,max(0,int(x/width*sw))),min(sh-1,max(0,int(y/height*sh))))

            def pixel_color(px,py):
                channels=pix.get_n_channels();stride=pix.get_rowstride();data=pix.get_pixels()
                off=py*stride+px*channels
                return int(data[off]),int(data[off+1]),int(data[off+2])

            def draw_loupe(_area,cr,width,height):
                cx,cy=source_pixel(pointer['x'],pointer['y'])
                half=LOUPE_PIXELS//2
                cr.arc(width/2,height/2,width/2-1,0,6.283185)
                cr.clip()
                for row in range(LOUPE_PIXELS):
                    for column in range(LOUPE_PIXELS):
                        px=min(sw-1,max(0,cx+column-half));py=min(sh-1,max(0,cy+row-half))
                        r,g,b=pixel_color(px,py)
                        cr.set_source_rgb(r/255,g/255,b/255)
                        cr.rectangle(column*LOUPE_CELL,row*LOUPE_CELL,LOUPE_CELL,LOUPE_CELL)
                        cr.fill()
                # The picked pixel, outlined in both light and dark.
                cr.set_line_width(2)
                cr.set_source_rgba(0,0,0,0.75)
                cr.rectangle(half*LOUPE_CELL,half*LOUPE_CELL,LOUPE_CELL,LOUPE_CELL);cr.stroke()
                cr.set_line_width(1)
                cr.set_source_rgba(1,1,1,0.95)
                cr.rectangle(half*LOUPE_CELL+1.5,half*LOUPE_CELL+1.5,LOUPE_CELL-3,LOUPE_CELL-3);cr.stroke()
                cr.reset_clip()
                cr.set_line_width(2)
                cr.set_source_rgba(1,1,1,0.9)
                cr.arc(width/2,height/2,width/2-1,0,6.283185);cr.stroke()
            loupe.set_draw_func(draw_loupe)

            motion=Gtk.EventControllerMotion()
            def moved(_motion,x,y):
                pointer.update(x=x,y=y)
                size=LOUPE_PIXELS*LOUPE_CELL
                # Keep the loupe beside the pointer and inside the poster.
                left=x+18 if x+18+size<=poster.get_width() else x-18-size
                top=y+18 if y+18+size<=poster.get_height() else y-18-size
                loupe.set_margin_start(max(0,int(left)));loupe.set_margin_top(max(0,int(top)))
                loupe.set_visible(True);loupe.queue_draw()
                r,g,b=pixel_color(*source_pixel(x,y))
                preview_label.set_text(f'#{r:02x}{g:02x}{b:02x}'.upper()+' · click to use')
            motion.connect('motion',moved)
            motion.connect('leave',lambda *_:(loupe.set_visible(False),preview_label.set_text(pending['color'].upper())))
            poster.add_controller(motion)

            try:
                poster.set_cursor_from_name(
                    'crosshair'
                )
            except Exception:
                pass

            shell.append(
                frame
            )

            shell.append(
                preview_label
            )

            preview_provider=Gtk.CssProvider()

            Gtk.StyleContext.add_provider_for_display(
                Gdk.Display.get_default(),
                preview_provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION+2,
            )

            def show_preview(color):
                pending[
                    'color'
                ]=color

                preview_label.set_text(
                    color.upper()
                )

                preview_provider.load_from_data(
                    (
                        '.accent-picker-art-frame { '
                        f'border-color: {color}; '
                        '}'
                    ).encode()
                )

            show_preview(
                initial_color
            )

            gesture=Gtk.GestureClick()

            def picked(
                _gesture,
                _press,
                x,
                y,
            ):
                width=max(
                    1,
                    poster.get_width(),
                )

                height=max(
                    1,
                    poster.get_height(),
                )

                r,g,b=pixel_color(*source_pixel(x,y))
                show_preview(
                    f'#{r:02x}{g:02x}{b:02x}'
                )

            gesture.connect(
                'released',
                picked,
            )

            poster.add_controller(
                gesture
            )

            # Suggestions from the artwork, most characteristic first.
            try:suggestions=ui_colors.accent_suggestions(artwork_pixels(source))
            except Exception:suggestions=[]
            if suggestions:
                shell.append(label('Suggestions','heading'))
                swatches=Gtk.Box(spacing=12,halign=Gtk.Align.CENTER)
                swatches.add_css_class('accent-suggestions')
                for name,color in suggestions:
                    choice=Gtk.Button(tooltip_text=name+' · '+color.upper())
                    choice.add_css_class('flat')
                    choice.update_property([Gtk.AccessibleProperty.LABEL],[name+' accent'])
                    stack=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=4)
                    dot=Gtk.DrawingArea(width_request=28,height_request=28,halign=Gtk.Align.CENTER)
                    def draw_dot(_area,cr,width,height,color=color):
                        rgba=Gdk.RGBA();rgba.parse(color)
                        cr.set_source_rgba(rgba.red,rgba.green,rgba.blue,1)
                        cr.arc(width/2,height/2,min(width,height)/2-1,0,6.283185);cr.fill()
                    dot.set_draw_func(draw_dot)
                    stack.append(dot)
                    caption=label(name,'caption');caption.set_halign(Gtk.Align.CENTER)
                    stack.append(caption)
                    choice.set_child(stack)
                    choice.connect('clicked',lambda _b,color=color:show_preview(color))
                    swatches.append(choice)
                shell.append(swatches)

            cancel=Gtk.Button(label='Cancel')
            cancel.connect('clicked',lambda *_:picker.close())

            def commit_accent(*_):
                set_color(
                    pending['color']
                )
                picker.close()

            done=Gtk.Button(label='Done')
            done.add_css_class('suggested-action')
            done.connect('clicked',commit_accent)

            # GNOME dialog layout: Cancel at the start of the header bar,
            # the confirming action at the end.
            header.set_show_end_title_buttons(False)
            header.pack_start(cancel)
            header.pack_end(done)

            def picker_closed(*_):
                if (
                    getattr(
                        self,
                        'accent_picker_window',
                        None,
                    )
                    is picker
                ):
                    self.accent_picker_window=None

                try:
                    Gtk.StyleContext.remove_provider_for_display(
                        Gdk.Display.get_default(),
                        preview_provider,
                    )
                except Exception:
                    pass

                return False

            picker.connect(
                'close-request',
                picker_closed,
            )

            picker.present()

        pick_button=button(
            'Edit',
            pick_accent_from_poster,
        )
        pick_button.set_valign(
            Gtk.Align.CENTER
        )
        accent_row.add_suffix(pick_button)

        artwork_title=label(
            'Artwork Credits',
            'heading',
        )
        appearance.append(
            artwork_title
        )

        credits=Gtk.Box(
            spacing=16,
            homogeneous=True,
            hexpand=True,
        )
        credits.add_css_class(
            'art-credit-pods'
        )
        appearance.append(
            credits
        )

        credit_specs=(
            (
                'Poster',
                'art_credit',
                'art_link',
            ),
            (
                'Wide Capsule',
                'capsule_credit',
                None,
            ),
            (
                'Hero',
                'hero_credit',
                'hero_link',
            ),
        )

        for credit_title,credit_key,link_key in credit_specs:
            pod=Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=5,
                hexpand=True,
            )
            pod.add_css_class(
                'art-credit-pod'
            )

            pod.append(
                label(
                    credit_title,
                    'heading',
                )
            )

            credit_text=label(
                game.get(credit_key)
                or 'Source information unavailable',
                'dim-label',
            )
            credit_text.set_wrap(
                True
            )
            credit_text.set_lines(
                2
            )
            credit_text.set_ellipsize(
                Pango.EllipsizeMode.END
            )
            pod.append(
                credit_text
            )

            if (
                link_key
                and game.get(link_key)
            ):
                source_uri=game[link_key]

                source_button=button(
                    'View Source',
                    lambda *_,
                    uri=source_uri:
                        Gio.AppInfo.launch_default_for_uri(
                            uri,
                            None,
                        ),
                )
                source_button.set_halign(
                    Gtk.Align.START
                )

                pod.append(
                    source_button
                )

            credits.append(
                pod
            )
        # Open Folder lives on the Overview game-folder row.
        play=button('Play', lambda *_:self.play_game(game), 'suggested-action')
        play.set_sensitive(not self.options.demo)
        detail_action_rows['Overview'].prepend(play)

    def play_game(self,game):
        if self.options.demo:return
        self.start('Preparing game launch',
                   lambda:game_launch.prepare_launch(self.service.config,game),
                   lambda request:game_launch.dispatch_launch(self.service.config,request,lambda uri:Gio.AppInfo.launch_default_for_uri(uri,None)))

    def record_test(self,game,finish=False):
        import functional_test
        def done(record):
            game['test_record']=record;self.details(game)
            if not finish and game.get('source')=='Steam' and str(game.get('appid','')).isdigit():
                Gio.AppInfo.launch_default_for_uri('steam://rungameid/'+str(game['appid']),None)
            self.toast('Functional test saved. Review the evidence and suggested fixes.' if finish else 'Test started. Play for a minute, then return here to finish.')
            if finish:self.show_functional_test(game)
        def work():
            host=getattr(self,'overlay_host',None)
            helper=functional_test.linux_helper(game,host)
            if finish:return game_notes.finish(self.service.config,game,helper=helper)
            probe=functional_test.linux_probe(self.service.config,host)
            try:
                from proton_overlay import parse_shortcut
                shortcut=parse_shortcut(self.settings.get('panel_hotkey','Delete'))[2]!=0
            except ValueError:shortcut=False
            checks=functional_test.preflight(game,self.settings,probe(game),shortcut)
            checks['helper']=helper.get('running')
            return game_notes.start(self.service.config,game,checks,probe)
        self.start('Finishing functional test' if finish else 'Checking test prerequisites',work,done)
    def show_functional_test(self,game):
        import functional_test
        test=game_notes.latest_test(game.get('test_record'))
        if not test:return
        d,b,f=self.open_panel('Functional test · '+game['name'])
        b.append(label('These checks show what ran. Check the picture yourself; you choose the final result.','dim-label'))
        for result in test['results']:
            group=Adw.PreferencesGroup(title=result['title'],description=result['state'].replace('-',' ').title())
            item=row(result['summary'],'\n'.join(result.get('evidence') or []));group.add(item)
            if result.get('fix'):group.add(row('Suggested fix',result['fix']))
            b.append(group)
        if test.get('suggestion'):
            def use(*_):
                record=game_notes.load(self.service.config,game['game']);record['status']=test['suggestion']
                game_notes.save(self.service.config,game['game'],record);game['test_record']=record
                d.close();self.details(game);self.toast('Test result saved')
            f.append(button('Use '+test['suggestion'],use))
        f.append(button('Bug Report',lambda *_:(d.close(),self.prepare_beta_reports([game]))))
    def show_reports(self,*_,issue=None):
        d,b,f=self.open_panel('Library status & reports')
        totals=Counter(g.get('test_record',{}).get('status','Untested') for g in self.games)
        # Same words as the status pills ("Bench" shows as N/A).
        b.append(label(' · '.join(f'{totals[state]} {"not applicable" if state=="Bench" else state.lower()}' for state in game_notes.STATES),'heading'))
        b.append(label('Diagnostics separate saved settings from captured runtime evidence. Nothing is uploaded.','dim-label'))
        # A bug report is about one game: each row has its own.
        for game in self.games:
            record=game.get('test_record',{});item=row(game['name'],record.get('status','Untested')+(' · test in progress' if record.get('active') else ''))
            item.add_suffix(button('Diagnose',lambda _,g=game:self.show_diagnostics(g)))
            report=button('Bug Report',lambda _,g=game:self.prepare_beta_reports([g],issue));report.set_valign(Gtk.Align.CENTER);item.add_suffix(report)
            b.append(item)
        if issue:b.append(label(f'Following up on issue #{issue}: choose the game it is about.','dim-label'))
        logs=Gtk.CheckButton(label='Include redacted logs from the latest captured test',active=False)
        notes=Gtk.CheckButton(label='Include my notes',active=False)
        b.append(logs);b.append(notes)
        export=button('Preview Support Report',lambda *_:self.start('Preparing redacted preview',lambda:game_notes.preview(self.service.config,self.games,logs.get_active(),notes.get_active()),self.preview_report),'forge-primary')
        export.set_sensitive(not self.options.demo);f.append(export)

    def preview_report(self,files):
        """The exact redacted text, reviewed before it is saved locally."""
        flow=OperationFlow(self,'report',[])
        body=flow._body()
        body.append(label('Review the exact text below. Redaction is best effort. Export saves this preview locally; nothing is submitted.','dim-label'))
        listing=Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        listing.add_css_class('boxed-list');listing.add_css_class('review-list')
        for name,text in files.items():
            view=Gtk.TextView(editable=False,monospace=True,wrap_mode=Gtk.WrapMode.WORD_CHAR)
            view.get_buffer().set_text(text)
            scroller=Gtk.ScrolledWindow(min_content_height=240,vexpand=True,hscrollbar_policy=Gtk.PolicyType.NEVER)
            scroller.set_child(view);listing.append(self.review_entry(name,'Review the exact report contents',badge='Report',details=scroller))
        body.append(listing)
        issue=Gtk.Button(label='Open Issue Form',halign=Gtk.Align.START)
        issue.connect('clicked',lambda *_:Gio.AppInfo.launch_default_for_uri('https://github.com/lrnolivia/rtxForge/issues/new',None))
        body.append(issue)
        scroll=Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,vexpand=True)
        scroll.set_child(body)
        def export(_review):
            flow.show_working('Exporting…')
            self.start('Exporting report',lambda:game_notes.export_preview(self.service.config,files),lambda path:self.finish_progress(True,'Saved '+str(path)))
        flow.review={'operation':'report','rows':[{'name':name} for name in files],'blocked':[]}
        flow.on_confirm=export
        flow._title(flow.review_title)
        flow.primary.set_label('Export')
        flow.primary.set_sensitive(not self.options.demo)
        flow._page('review',scroll)

    # ---------- beta reports (scripts/beta_report.py) ----------

    # Desktop and Game Mode draw their own report screens; these three build the same report for both.
    def beta_report_drafts(self,games):
        """One draft per game from what this computer verifies. Reading install records hashes the managed files: run it off the main thread."""
        import beta_report,compat_list
        try:
            import app_update
            channel=app_update.channel()
        except Exception:channel=''
        selected=compat_list.package_label(self.settings.get('runtime_provider',''))
        shared=beta_report.context(getattr(self,'hardware_info',None) or {},APP_VERSION,channel,selected)
        return [beta_report.draft(game,shared,game.get('test_record')) for game in games]

    def beta_report_files(self,reports,games,include_logs,include_notes):
        """The redacted preview, frozen: export writes exactly these bytes."""
        import beta_report
        try:
            collected={r['id']:beta_report.collect(g,g.get('test_record')) for r,g in zip(reports,games)} if include_logs else None
            saved={r['id']:(g.get('test_record') or {}).get('notes','') for r,g in zip(reports,games)} if include_notes else None
            return beta_report.bundle(reports,collected,saved)
        except Exception as error:return {'error':str(error)}

    def beta_report_export(self,preview,documents):
        import beta_report
        try:return beta_report.export(preview,beta_report.folder(self.service.config,documents))
        except Exception as error:return {'error':str(error)}

    def prepare_beta_reports(self,games,issue=None):
        """Bug Report: one game, what happened first, then Send. The loew.fi report service files it on GitHub."""
        games=list(games)
        if not games:return
        if self.busy and self.task_kind!='art':
            self.toast('Wait for the current task to finish, then prepare the report.');return
        if len(games)>1:self.choose_report_game(games,issue);return
        game=games[0]
        flow=OperationFlow(self,'report',[game],'Bug Report')
        flow.show_working('Checking this computer and the game’s install record…')
        self.start('Preparing the bug report',lambda:self.beta_report_drafts([game]),
                   lambda reports:self.beta_report_editor(flow,game,reports[0],{'logs':True},issue))

    def choose_report_game(self,games,issue=None):
        """A report is about one game; with several to choose from, ask which."""
        d,b,f=self.open_panel('Bug Report',width=560,height=560)
        b.append(label('Which game is it about?','dim-label'))
        search=Gtk.SearchEntry(placeholder_text='Search your library')
        b.append(search)
        listing=Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE);listing.add_css_class('boxed-list')
        rows=[]
        def chosen(game):
            d.force_close();self.prepare_beta_reports([game],issue)
        for game in games:
            item=row(game['name']);item.set_activatable(True)
            item.add_suffix(Gtk.Image.new_from_icon_name('go-next-symbolic'))
            item.connect('activated',lambda _row,g=game:chosen(g))
            listing.append(item);rows.append((item,game))
        search.connect('search-changed',lambda entry:[item.set_visible(entry.get_text().casefold() in g['name'].casefold()) for item,g in rows])
        scroll=Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,vexpand=True,min_content_height=320);scroll.set_child(listing)
        b.append(scroll)

    # ---------- bug reports (scripts/beta_report.py) ----------

    def beta_report_editor(self,flow,game,report,options,issue=None):
        """One screen: what happened, NR and MFG, logs, and the detected details folded underneath."""
        import beta_report
        if flow.closed:return
        if issue and not report['fields'].get('observations'):beta_report.correct(report,'observations',f'Follow-up to #{issue}: ')
        flow._title('Report a problem')
        body=flow._body()
        heading=label(report['name'] or game['name'],'title-3');heading.set_wrap(True);body.append(heading)
        body.append(label('Goes to rtxForge’s issues on GitHub. What you write and the details below are public; logs stay private.','dim-label'))
        # Preview mode shows the whole flow but never sends.
        def ready(*_):flow.primary.set_sensitive(not beta_report.problems(report) and not self.options.demo)
        body.append(label('What happened?','heading'))
        view=Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR,height_request=140,accepts_tab=False)
        view.add_css_class('game-notes');view.get_buffer().set_text(report['fields'].get('observations') or '')
        view.update_property([Gtk.AccessibleProperty.LABEL],['What happened?'])
        view.get_buffer().connect('changed',lambda buffer:(beta_report.correct(report,'observations',buffer.get_text(buffer.get_start_iter(),buffer.get_end_iter(),True)),ready()))
        body.append(view)
        hint=label('What you did, what you expected, and what you saw. Include exact errors.','dim-label');hint.add_css_class('caption')
        body.append(hint)
        results=Adw.PreferencesGroup()
        for key,name in (('nr-result','NR'),('mfg-result','MFG')):
            original=report['fields'].get(key) or ''
            toggles=Adw.ToggleGroup(valign=Gtk.Align.CENTER)
            for toggle,text in (('worked','Worked'),('failed','Didn’t work'),('untested','Didn’t test')):
                toggles.add(Adw.Toggle(name=toggle,label=text))
            toggles.set_active_name({'Working in-game':'worked','Not working in-game':'failed'}.get(original,'untested'))
            def picked(group,_spec,key=key,original=original):
                value={'worked':'Working in-game','failed':'Not working in-game'}.get(group.get_active_name())
                if value is None:value=original if original not in ('Working in-game','Not working in-game','') else 'Installed, not tested'
                beta_report.correct(report,key,value)
            toggles.connect('notify::active-name',picked)
            item=row(name);item.add_suffix(toggles);results.add(item)
        logs=Adw.SwitchRow(title='Include logs',subtitle='Sent privately to the rtxForge maintainers.',active=options['logs'])
        logs.connect('notify::active',lambda switch,*_:options.update(logs=switch.get_active()))
        results.add(logs)
        body.append(results)
        summary=' · '.join(v for v in (report['fields'].get(k) for k in ('platform','gpu','feature-package')) if v)
        details=Adw.ExpanderRow(title='Details we’ll include',subtitle=summary)
        details.set_use_markup(False);details.set_subtitle_lines(1)
        for key,name in beta_report.FIELDS:
            if key not in ('observations','nr-result','mfg-result'):details.add_row(self.beta_report_field(report,key,name,ready))
        listing=Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE);listing.add_css_class('boxed-list');listing.append(details)
        body.append(listing)
        see=Gtk.Button(label='See exactly what’s sent',halign=Gtk.Align.START);see.add_css_class('flat')
        see.connect('clicked',lambda *_:self.beta_report_outline(flow,game,report,options,issue))
        body.append(see)
        scroll=Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,vexpand=True);scroll.set_child(body)
        flow.review={'operation':'report','rows':[{'name':report['name']}],'blocked':[]}
        flow.on_confirm=lambda _review:self.send_beta_report(flow,game,report,options,issue)
        flow.dialog.set_can_close(True)
        flow.primary.set_visible(True);flow.primary.set_label('Send Report')
        flow.cancel_button.set_visible(True);flow.cancel_button.set_label('Cancel')
        flow._page('review',scroll)
        ready()
        GLib.idle_add(view.grab_focus)

    def beta_report_field(self,report,key,name,changed):
        """One detected field, its value, and where that value came from."""
        import beta_report
        source=beta_report.SOURCES.get(report['sources'].get(key),'')
        value=report['fields'].get(key) or ''
        if key in beta_report.CHOICES:
            choices=list(beta_report.CHOICES[key])
            field=Adw.ComboRow(title=name,subtitle=source,model=Gtk.StringList.new(['Choose…',*choices]))
            field.set_selected(choices.index(value)+1 if value in choices else 0)
            def picked(row,_):
                index=row.get_selected()
                beta_report.correct(report,key,choices[index-1] if index>0 else '')
                row.set_subtitle(beta_report.SOURCES['yours']);changed()
            field.connect('notify::selected',picked)
            return field
        field=Adw.EntryRow(title=f'{name} · {source}' if source else name)
        field.set_text(value)
        field.connect('changed',lambda row:(beta_report.correct(report,key,row.get_text()),changed()))
        return field

    def beta_report_outline(self,flow,game,report,options,issue):
        """'See exactly what's sent', built from the same redacted files Send uses."""
        import beta_report
        if self.busy:
            self.toast('Wait for the current task to finish, then try again.');return
        include=options['logs']
        def work():
            preview=self.beta_report_files([report],[game],include,False)
            return preview if 'error' in preview else beta_report.outline(report,preview)
        flow.show_working('Reading logs and preparing what’s sent…' if include else 'Preparing what’s sent…')
        self.start('Preparing what’s sent',work,lambda outline:self.show_beta_report_outline(flow,game,report,options,issue,outline))

    def show_beta_report_outline(self,flow,game,report,options,issue,outline):
        if flow.closed:return
        if 'error' in outline:
            flow.show_done(False,outline['error'],title='Could not prepare the report');return
        body=flow._body()
        body.append(label('Public on GitHub','heading'))
        title=label(outline['title']);title.set_wrap(True);title.set_selectable(True);body.append(title)
        text=Gtk.TextView(editable=False,monospace=True,wrap_mode=Gtk.WrapMode.WORD_CHAR,cursor_visible=False)
        text.get_buffer().set_text(outline['text']);body.append(text)
        body.append(label('Private: only the rtxForge maintainers' if options['logs'] else 'Logs: not included','heading'))
        listing=Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        listing.add_css_class('boxed-list');listing.add_css_class('review-list')
        for log in outline['logs']:
            view=Gtk.TextView(editable=False,monospace=True,wrap_mode=Gtk.WrapMode.WORD_CHAR)
            view.get_buffer().set_text(log['text'] if len(log['text'])<=40000 else '…'+log['text'][-40000:])
            scroller=Gtk.ScrolledWindow(min_content_height=220,vexpand=True,hscrollbar_policy=Gtk.PolicyType.NEVER);scroller.set_child(view)
            listing.append(self.review_entry(log['name'],log['detail'],badge='Log',details=scroller))
        for item in outline['skipped']:
            listing.append(self.review_entry(item['name'],item['reason'],badge='Skipped',icon='dialog-information-symbolic'))
        if outline['logs'] or outline['skipped']:body.append(listing)
        body.append(label('Redaction is best effort: check for anything personal before you send.','dim-label'))
        scroll=Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,vexpand=True);scroll.set_child(body)
        flow._title('What’s sent')
        flow.on_confirm=lambda _review:self.beta_report_editor(flow,game,report,options,issue)
        flow.dialog.set_can_close(True)
        flow.primary.set_visible(True);flow.primary.set_label('Back');flow.primary.set_sensitive(True)
        flow.cancel_button.set_visible(False)
        flow._page('review',scroll)

    def send_beta_report(self,flow,game,report,options,issue):
        """Keep a copy on this computer, then send; the service files the issue and keeps logs private."""
        import beta_report
        if self.busy:
            self.toast('Wait for the current task to finish, then send again.');return
        if beta_report.problems(report) or self.options.demo:return
        include=options['logs']
        documents=GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOCUMENTS)
        def work():
            preview=self.beta_report_files([report],[game],include,False)
            if 'error' in preview:return {'sent':False,'error':preview['error'],'path':''}
            try:return beta_report.deliver(report,preview,beta_report.folder(self.service.config,documents),include)
            except Exception as error:return {'sent':False,'error':str(error),'path':''}
        flow.show_working('Reading and redacting logs, then sending…' if include else 'Sending…')
        self.start('Sending the bug report',work,lambda result:self.beta_report_sent(flow,game,report,options,issue,result))

    def beta_report_sent(self,flow,game,report,options,issue,result):
        """The issue number, or why it couldn't go, with Try again. The copy stays either way."""
        if flow.closed:return
        if result.get('sent'):
            flow.show_done(True,f"Thanks! It’s issue #{result['number']} on GitHub. A copy is saved in {Path(result['path']).parent}.",title='Report sent')
            view=Gtk.Button(label='View on GitHub',halign=Gtk.Align.CENTER);view.add_css_class('pill')
            view.connect('clicked',lambda *_:Gio.AppInfo.launch_default_for_uri(result['url'],None))
            flow.content.set_child(view)
            return
        flow.show_done(False,result.get('error') or 'The report service didn’t answer.',title='Couldn’t send the report')
        actions=Gtk.Box(spacing=8,halign=Gtk.Align.CENTER)
        retry=Gtk.Button(label='Try again');retry.add_css_class('pill');retry.add_css_class('suggested-action')
        retry.connect('clicked',lambda *_:self.beta_report_editor(flow,game,report,options,issue))
        actions.append(retry)
        if result.get('path'):
            folder=Gtk.Button(label='Open Folder');folder.add_css_class('pill')
            folder.connect('clicked',lambda *_:self.open_report_folder(Path(result['path'])))
            actions.append(folder)
        flow.content.set_child(actions)

    def copy_text(self,text,done='Copied'):
        """Copy to the clipboard; when it's unavailable, say where the same text can be found."""
        try:self.get_clipboard().set(str(text))
        except Exception:self.toast('Couldn’t copy. The same text is in report.md inside the saved ZIP.');return
        self.toast(done)

    def open_report_folder(self,path):
        def opened(launcher,result):
            try:launcher.open_containing_folder_finish(result)
            except GLib.Error:self.toast('Couldn’t open the folder. Use Copy Path instead.')
        Gtk.FileLauncher.new(Gio.File.new_for_path(str(path))).open_containing_folder(self,None,opened)

    def open_support_link(self):
        """An rtxforge://support/logs link opens the report panel once the library is scanned."""
        link,self.options.link=getattr(self.options,'link',None),None
        if getattr(self.options,'link_refused',False):
            self.options.link_refused=False;self.toast('Ignored a link rtxForge doesn’t recognise.')
        if link:self.show_reports(issue=link['issue'])

    def new_operation_flow(self,operation,games,title=None):
        """The operation dialog for the visible interface: Game Mode draws its own."""
        return OperationFlow(self,operation,games,title)

    def launch_action(self,operation,entire=False,targets=None,visual_settings=None,_presets_confirmed=False,_flow=None):
        if self.busy and self.task_kind!='art':return
        rows=(
            targets
            if targets is not None
            else (
                list(
                    self.games
                )
                if entire
                else [
                    game
                    for game in self.games
                    if game.get(
                        'game'
                    )
                    in self.selected_game_ids
                ]
            )
        )
        if operation!='update':rows=[g for g in rows if not g.get('blocked')]
        if entire and operation in ('install','repair'):rows=[g for g in rows if g.get('test_record',{}).get('status')!='Bench']
        if operation=='reset':rows=[g for g in rows if g.get('installed')]
        if not rows:self.toast('No eligible games selected.');return
        # Windows installs only need their Proton setting here: no presets step.
        if operation=='install' and rows and all(self.needs_linux_setup(g) for g in rows):_presets_confirmed=True
        if operation=='install' and not _presets_confirmed:
            # Stage 1 (install only): presets, in the same dialog as the rest.
            flow=self.new_operation_flow(operation,rows)
            tuning,widgets=self.tuning_controls(visual_settings if visual_settings is not None else rows[0] if len(rows)==1 else self.tuning_values(self.tuning_widgets),installation=True)
            flow.show_presets(tuning,lambda:self.launch_action(operation,entire,targets,self.tuning_values(widgets),True,_flow=flow))
            return
        applying_strength=operation=='reset' and entire and self.defaults_changed()
        title={'install':'Install Features','update':'Update / Repair Features','repair':'Repair Feature Files','uninstall':'Restore Original Files','reset':'Reset Presets'}[operation]
        if applying_strength:title='Apply Settings to Library'
        elif operation=='reset' and visual_settings is not None:title='Apply Presets'
        self.operation_previous=targets[0] if targets and len(targets)==1 else None

        self.operation_cancel=threading.Event();self.operation_executing=False
        self.operation_games=rows
        flow=_flow if _flow is not None and not _flow.closed else self.new_operation_flow(operation,rows,title if operation=='repair' else None)
        flow.games=rows
        flow.show_checking()

        if self.options.demo:
            preview={'kind':'batch','operation':operation,'title':title,'plans':[],'rows':[{'name':r['name'],'detail':'2 file changes'} for r in rows[:4]],'blocked':[{'name':'Example protected game','reason':'Another graphics tool is installed.'}]}
            if getattr(self,'flow_hold_checking',False):
                self.flow_release_checking=lambda:self.action_ready(preview)
                return
            self.action_ready(preview);return
        mode=self.mode;adopt=self.settings['recognize_previous'];values=self.tuning_values(self.tuning_widgets) if entire and operation=='reset' else visual_settings
        scope=self.prepare_scope(rows,targets)
        supported=getattr(self.service,'prepare_supported',None) if operation=='install' and mode!='mfg-only' else None
        if supported is not None:
            # Install also reviews games that support only part of NR + MFG (opt-in second review).
            self.start('Preparing '+title.lower(),lambda:supported(rows,mode,operation,adopt,visual_settings=values,**scope),self.action_ready)
            return
        self.start('Preparing '+title.lower(),lambda:self.service.prepare(rows,mode,operation,adopt,visual_settings=values,save_defaults=entire and operation=='reset',**scope),self.action_ready)
    def live_smoke_begin(self,footer):
        """Interactive, write-disabled preview of Progress -> Done."""
        self.live_smoke_footer=footer
        self.live_smoke_rows=list(
            getattr(self,'operation_games',[])
        )
        self.live_smoke_index=0

        if not self.live_smoke_rows:
            return

        targets=[]

        poster_target=(
            getattr(self,'job_poster_frame',None)
            or getattr(self,'job_poster',None)
        )

        if poster_target is not None:
            targets.append(poster_target)

        if getattr(self,'job_bar',None) is not None:
            targets.append(self.job_bar)

        for target in targets:
            target.set_tooltip_text(
                'Live Smoke · click to advance preview'
            )

            gesture=Gtk.GestureClick()

            gesture.connect(
                'released',
                lambda *_:self.live_smoke_next(),
            )

            target.add_controller(gesture)

        # Populate the first visual state immediately.
        self.live_smoke_next()

    def live_smoke_next(self):
        """Advance one fake operation step; final click shows Done."""
        rows=getattr(
            self,
            'live_smoke_rows',
            [],
        )

        if not rows:
            return

        index=getattr(
            self,
            'live_smoke_index',
            0,
        )

        # One click after the final game transitions to Done.
        if index>=len(rows):
            self.operation_cancel=None

            self.finish_progress(
                True,
                f"{len(rows)} game"
                f"{'s' if len(rows)!=1 else ''} updated.",
                self.live_smoke_footer,
            )

            return

        game=rows[index]

        self.update_progress_art(
            game['name']
        )

        if getattr(self,'job_counter',None):
            self.job_counter.set_text(
                f"{index+1} / {len(rows)}"
            )

        if getattr(self,'job_caption',None):
            self.job_caption.set_text(
                'Applying preview changes…'
            )

        if getattr(self,'job_bar',None):
            self.job_bar.set_fraction(
                (index+1)/(len(rows)+1)
            )

        self.live_smoke_index=index+1

    def progress_view(self,body,message):
        clear(body)

        body.remove_css_class('panel-body')
        body.add_css_class('progress-content')

        body.set_vexpand(True)
        body.set_valign(Gtk.Align.FILL)

        body.set_margin_top(0)
        body.set_margin_bottom(0)
        body.set_margin_start(0)
        body.set_margin_end(0)

        # Compact operation poster.
        # Compact 140x210 operation poster.
        POSTER_WIDTH=140
        POSTER_HEIGHT=210

        # Allowance for the poster frame/padding.
        POSTER_FRAME_WIDTH=146
        POSTER_FRAME_HEIGHT=216

        # The active-operation modal follows the poster's height instead
        # of using an unrelated fixed height.
        #
        # progress-content currently contributes:
        #   30px top padding
        #   26px bottom padding
        PANEL_VERTICAL_PADDING=48

        self.dialog.set_content_width(640)
        self.dialog.set_content_height(
            POSTER_FRAME_HEIGHT + PANEL_VERTICAL_PADDING
        )

        if getattr(self,'progress_dialog',None)!=self.dialog:
            box=self.dialog.get_child()

            # open_panel() gives every ordinary dialog a HeaderBar and
            # Gtk.ScrolledWindow. Progress / Done replaces that generic
            # composition completely, so do not leave either widget
            # lurking underneath the cinematic presentation.
            #
            # In particular, merely hiding the scrollbar is not enough:
            # GTK overlay scrollbars can reveal themselves again on
            # pointer hover. Remove the ScrolledWindow itself.
            header=box.get_first_child()
            scroll=(
                header.get_next_sibling()
                if header is not None
                else None
            )

            if isinstance(
                scroll,
                Gtk.ScrolledWindow,
            ):
                scroll.set_child(
                    None
                )
                box.remove(
                    scroll
                )

            if header is not None:
                box.remove(
                    header
                )

            if body.get_parent() is None:
                box.prepend(
                    body
                )

            self.dialog.set_child(None)

            self.progress_shell=Gtk.Overlay()
            self.progress_shell.set_overflow(Gtk.Overflow.HIDDEN)
            self.dialog.set_child(self.progress_shell)

            self.dialog.add_css_class('art-progress')

            # ACTIVE operation only: current game's hero backdrop.
            self.job_art=Gtk.Stack(
                transition_type=Gtk.StackTransitionType.CROSSFADE,
                transition_duration=500,
            )

            self.job_pictures=[
                SoftBackdropPicture(
                    content_fit=Gtk.ContentFit.COVER,
                    can_shrink=True,
                )
                for _ in range(2)
            ]

            for i,picture in enumerate(self.job_pictures):
                self.job_art.add_named(picture,str(i))

            self.job_art.set_visible(False)
            self.progress_shell.set_child(self.job_art)

            self.progress_shade=Gtk.Box()
            self.progress_shade.add_css_class('progress-shade')
            self.progress_shell.add_overlay(self.progress_shade)

            box.add_css_class('progress-panel')
            box.set_overflow(Gtk.Overflow.HIDDEN)

            self.progress_shell.add_overlay(box)
            self.progress_shell.set_measure_overlay(box,True)

            self.progress_dialog=self.dialog
            self.progress_panel=box

            self.job_picture_index=0
            self.job_current_game=None
            self.job_accent=None

        center=Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            valign=Gtk.Align.FILL,
            vexpand=True,
        )

        body.append(center)

        line=Gtk.Box(
            spacing=22,
            halign=Gtk.Align.FILL,
            valign=Gtk.Align.CENTER,
            vexpand=True,
        )

        center.append(line)

        # ----------------------------------------------------
        # POSTER
        # ----------------------------------------------------

        self.job_poster=Gtk.Stack(
            transition_type=Gtk.StackTransitionType.CROSSFADE,
            transition_duration=400,
            width_request=POSTER_WIDTH,
            height_request=POSTER_HEIGHT,
            halign=Gtk.Align.CENTER,
            valign=Gtk.Align.CENTER,
        )

        self.job_poster.add_css_class('progress-poster')

        # THIS is the clipping surface for the image.
        self.job_poster.set_overflow(Gtk.Overflow.HIDDEN)

        self.poster_images=[
            CoverPicture(
                content_fit=Gtk.ContentFit.COVER,
                can_shrink=True,
            )
            for _ in range(2)
        ]

        for picture in self.poster_images:
            picture.cover_width=POSTER_WIDTH
            picture.cover_ratio=2/3

        for i,picture in enumerate(self.poster_images):
            self.job_poster.add_named(picture,str(i))

        self.job_poster_frame=Gtk.Frame(
            width_request=POSTER_FRAME_WIDTH,
            height_request=POSTER_FRAME_HEIGHT,
            halign=Gtk.Align.CENTER,
            valign=Gtk.Align.CENTER,
        )

        self.job_poster_frame.add_css_class(
            'progress-poster-frame'
        )

        # Important: do NOT clip the outer accent frame.
        self.job_poster_frame.set_overflow(
            Gtk.Overflow.VISIBLE
        )

        self.job_poster_frame.set_child(
            self.job_poster
        )

        line.append(self.job_poster_frame)

        # ----------------------------------------------------
        # RIGHT COLUMN
        #
        # Exactly the same height as the poster frame.
        # Center content stays centered; Cancel occupies the end slot.
        # ----------------------------------------------------

        # The entire right-side coordinate space is exactly as tall
        # as the poster frame. Nothing here centers against the modal.
        right=Gtk.Overlay(
            hexpand=True,
            height_request=POSTER_FRAME_HEIGHT,
            valign=Gtk.Align.CENTER,
        )

        right.set_size_request(
            -1,
            POSTER_FRAME_HEIGHT,
        )

        right.set_vexpand(False)

        line.append(right)

        # Full-poster-height slot. The actual information cluster is
        # centered inside THIS, not inside the dialog.
        # Dedicated poster-height centering plane.
        #
        # This is intentionally independent of the modal's own height.
        # The visible status/progress cluster is geometrically centered
        # against the poster frame itself.
        center_slot=Gtk.CenterBox(
            orientation=Gtk.Orientation.VERTICAL,
            hexpand=True,
            height_request=POSTER_FRAME_HEIGHT,
            valign=Gtk.Align.CENTER,
        )

        center_slot.set_vexpand(False)

        right.set_child(center_slot)

        inner=Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=5,
            halign=Gtk.Align.FILL,
            valign=Gtk.Align.CENTER,
            hexpand=True,
        )

        center_slot.set_center_widget(
            inner
        )

        self.job_counter=label(
            'Preparing…',
            'dim-label',
        )
        inner.append(self.job_counter)

        self.job_label=label(
            '',
            'job-title',
        )
        self.job_label.set_max_width_chars(28)
        inner.append(self.job_label)

        self.job_caption=label(message)
        self.job_caption.set_max_width_chars(38)
        inner.append(self.job_caption)

        self.job_bar=Gtk.ProgressBar()
        self.job_bar.set_hexpand(True)
        inner.append(self.job_bar)

        # Cancel now lives INSIDE the same vertical envelope as the poster.
        # Its bottom edge therefore aligns with the poster frame.
        self.progress_cancel_box=Gtk.Box(
            halign=Gtk.Align.END,
            valign=Gtk.Align.END,
        )

        # Cancel occupies the same poster-height space, but because it is
        # an overlay it NEVER participates in the centered content's
        # measurement or positioning.
        right.add_overlay(
            self.progress_cancel_box
        )

        right.set_measure_overlay(
            self.progress_cancel_box,
            False,
        )

        # The old footer is not part of the active-operation composition.
        footer=self.progress_panel.get_last_child()
        clear(footer)
        footer.set_visible(False)

        self.progress_body=body
        self.progress_footer=footer

        self.job_current_game=None

        # Recreate Cancel in its new inline location.
        self.add_cancel(footer)

        self.update_progress_art('')

    def update_progress_art(self,name):
        if not getattr(self,'job_label',None) or not hasattr(self,'job_art'):
            return

        games=getattr(self,'operation_games',[])

        game=next(
            (g for g in games if g['name']==name),
            games[0] if games else None,
        )

        if not game or game['game']==getattr(
            self,
            'job_current_game',
            None,
        ):
            return

        self.job_current_game=game['game']
        self.job_picture_index=1-self.job_picture_index

        # Progress keeps a solid neutral surface; only the compact poster changes.
        self.job_art.set_visible(False)

        if poster_art_path(game):
            try:
                self.poster_images[
                    self.job_picture_index
                ].set_paintable(
                    Gdk.Texture.new_from_filename(
                        poster_art_path(game)
                    )
                )

                self.job_poster.set_visible_child_name(
                    str(self.job_picture_index)
                )
            except Exception:
                pass

        else:
            self.poster_images[self.job_picture_index].set_paintable(None)
            self.job_poster.set_visible_child_name(str(self.job_picture_index))

        # Accent still drives title/progress treatment.
        # It no longer touches either border.
        if self.job_accent:
            self.dialog.remove_css_class(self.job_accent)

        self.job_accent=game.get('accent_class')

        if self.job_accent:
            self.dialog.add_css_class(self.job_accent)

        self.job_label.set_text(game['name'])

    def animate_dialog_width(self,target,duration=280):
        """Smoothly resize the active Adw.Dialog horizontally."""

        dialog=self.dialog

        if dialog is None:
            return

        try:
            start=int(dialog.get_content_width())
        except Exception:
            start=640

        target=int(target)

        if start==target or not Gtk.Settings.get_default().get_property('gtk-enable-animations'):
            dialog.set_content_width(target)
            return

        started=time.monotonic()

        def tick():
            if self.dialog is not dialog:
                return False

            if not Gtk.Settings.get_default().get_property('gtk-enable-animations'):
                dialog.set_content_width(target)
                return False
            elapsed=(time.monotonic()-started)*1000.0
            t=min(1.0,elapsed/max(1,duration))

            # Cubic ease-out: quick initial motion with a soft landing.
            eased=1.0-(1.0-t)**3

            width=round(
                start+(target-start)*eased
            )

            dialog.set_content_width(width)

            return t<1.0

        self.add_tick_callback(lambda _widget,_clock:tick())

    def animate_dialog_height(self,dialog,target,duration=240):
        if dialog is None or self.dialog is not dialog:return
        source=getattr(self,'detail_resize_source',0)
        if source:
            try:self.remove_tick_callback(source)
            except Exception:pass
            self.detail_resize_source=0
        try:start=int(dialog.get_content_height())
        except Exception:start=int(target)
        target=max(1,int(target))
        if start==target or not Gtk.Settings.get_default().get_property('gtk-enable-animations'):
            dialog.set_content_height(target);return
        started=time.monotonic()
        def tick():
            if self.dialog is not dialog:
                self.detail_resize_source=0
                return False
            if not Gtk.Settings.get_default().get_property('gtk-enable-animations'):
                dialog.set_content_height(target)
                self.detail_resize_source=0
                return False
            t=min(1.0,(time.monotonic()-started)*1000.0/max(1,duration))
            eased=1.0-(1.0-t)**3
            dialog.set_content_height(round(start+(target-start)*eased))
            if t>=1.0:self.detail_resize_source=0
            return t<1.0
        self.detail_resize_source=self.add_tick_callback(lambda _widget,_clock:tick())


    def finish_progress(self,success,message,footer=None,title=None):
        """Stage 5: Done, Could not finish or Cancelled."""
        flow=getattr(self,'operation_flow',None)
        if flow is None or flow.closed:
            flow=self.new_operation_flow(getattr(self,'review',None) and self.review.get('operation') or 'install',getattr(self,'operation_games',[]))
        friendly=message if success else user_messages.friendly_error(message)
        flow.show_done(success,friendly,title,technical=None if success or title else message)
        self.job_label=None

    def add_cancel(self,footer):
        target=getattr(
            self,
            'progress_cancel_box',
            None,
        )

        if target is None:
            footer.set_visible(True)
            footer.add_css_class('progress-footer')
            footer.set_spacing(6)

            footer.set_margin_top(2)
            footer.set_margin_bottom(20)
            footer.set_margin_start(28)
            footer.set_margin_end(28)

            target=footer

        # progress_view() and execute() can both request Cancel.
        # Never create two buttons in the same target.
        if target.get_first_child() is not None:
            return

        def cancel(w):
            self.operation_cancel.set()

            w.set_sensitive(False)
            w.set_label('Undoing…')

            if self.job_label:
                self.job_caption.set_text(
                    'Finishing safely, then undoing changes…'
                )

            if not self.busy:
                self.dialog.force_close()
                self.dialog=None

                if self.operation_previous:
                    self.details(
                        self.operation_previous
                    )

        cancel_button=button(
            'Cancel',
            cancel,
        )

        if target is not footer:
            cancel_button.add_css_class(
                'progress-inline-cancel'
            )

        target.append(
            cancel_button
        )

    def review_write(self,operation,review=None,run=None,prepare=None,details=None,trust=None,note=None,done=None,extra=None):
        """Checking → Review → Working → Done for every other reviewed write.

        prepare() builds the review off the main thread (Checking); run(review)
        performs exactly what was shown and returns the Done message.
        """
        if self.busy and self.task_kind!='art':return None
        flow=self.new_operation_flow(operation,[])
        def show(result):
            if flow.closed:return
            flow.show_review(result,confirm,details,enabled=not self.options.demo,trust=trust,note=note,extra=extra)
        def confirm(result):
            if self.options.demo:return
            flow.show_working(flow.progress_verb+'…')
            def finished(value):
                message=done(value) if done else value
                if not flow.closed:self.finish_progress(True,str(message))
            self.start(flow.progress_verb,lambda:run(result),finished)
        if prepare is not None:
            flow.show_working('Checking…',cancellable=True)
            self.start('Checking',prepare,show)
        else:
            show(review)
        return flow

    def review_details(self,review):
        """The "Install · DLSS-Unlocked · MFG 4×" line under the review summary."""
        operation=review.get('operation','install')
        details=[OPERATION_WORDS.get(operation,OPERATION_WORDS['reset'])[1]]
        if operation=='update':
            details.append('Keep each game’s package, feature mode, tuning, and original backups.')
        if operation in ('install','repair','reset'):
            provider=self.settings.get('runtime_provider',library_media.default_provider())
            details.append(action_labels.provider_name(provider))
            mfg=review.get('mfg_multiplier')
            if mfg is not None:details.append('MFG '+('Auto' if mfg=='auto' else 'Off' if mfg==0 else str(mfg)+'×'))
        return details

    def action_ready(self,review,*_legacy):
        """Stage 3: the review, in the operation's dialog."""
        self.review=review
        operation=review.get('operation') or {'rollback':'recovery','restore-cleanup':'recovery','operation':'recovery','cleanup':'cleanup'}.get(review.get('kind'),'install')
        review.setdefault('operation',operation)
        flow=getattr(self,'operation_flow',None)
        if flow is None or flow.closed or flow.operation!=operation:
            flow=self.new_operation_flow(operation,getattr(self,'operation_games',[]) or self.games)
        offers=review.get('supported') or []
        review['_chosen_offers']=[]
        extra=self.supported_offers(review,offers,flow) if offers else None
        if operation=='install' and (review.get('rows') or offers) and not self.options.demo and nr_addons.enabled():
            import nr_install
            group=Adw.PreferencesGroup(title='Split Render',
                description='Optional. Review the DLSS 5 NR setup each game will receive after its main package installs.')
            results=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=6)
            revision=0
            def choose(choice):
                nonlocal revision
                revision+=1
                current=revision
                review['_split_ready']=False
                flow.primary.set_sensitive(False)
                clear(results)
                results.append(label('Preparing Split Render…','dim-label'))
                def ready(staged,rows,error):
                    if flow.closed or flow.stage!='review' or current!=revision:return False
                    clear(results)
                    if error:
                        results.append(label(user_messages.friendly_error(str(error))+' Change the setup or choose None to continue.','dim-label'))
                        return False
                    nr_install.attach_after_packages(staged)
                    if rows:
                        listing=Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
                        listing.add_css_class('boxed-list');listing.add_css_class('review-list')
                        for item in rows:
                            reason=item.get('reason')
                            listing.append(self.review_entry(item['name'],
                                reason or item['summary'],
                                self.review_game(item['name'],item['game']), 'Skipped' if reason else 'Ready',
                                item.get('details'), icon='dialog-warning-symbolic' if reason else 'text-x-generic-symbolic'))
                        results.append(listing)
                    flow._fit(flow.content,flow.dialog.get_content_width())
                    review['_split_ready']=True
                    flow.primary.set_sensitive(bool(review.get('rows') or review['_chosen_offers']))
                    return False
                def prepare():
                    try:
                        staged,rows=nr_install.prepare_after_packages(self.service.config,
                            [review,*[offer['review'] for offer in offers]],choice,(self.hardware_info or {}).get('family') or 'ada')
                    except Exception as error:
                        GLib.idle_add(ready,None,[],error)
                    else:
                        GLib.idle_add(ready,staged,rows,None)
                def start():
                    if not flow.closed and current==revision:
                        threading.Thread(target=prepare,daemon=True).start()
                    return False
                GLib.timeout_add(180,start)
            group.add(self.nr_install_picker(choose))
            group.add(results)
            if extra is None:extra=group
            else:extra.append(group)
        flow.show_review(review,self.execute,self.review_details(review),enabled=not self.options.demo,extra=extra)

    def supported_offers(self,review,offers,flow):
        """Games that support only part of the request: each is an explicit, separate opt-in."""
        box=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=10)
        box.append(label('Also available with fewer features','heading'))
        box.append(label('These games support part of what you asked for. Choose any you want to set up as well.','dim-label'))
        names={g.get('game'):g.get('name') for g in self.games}
        for offer in offers:
            card=Gtk.Box(spacing=12);card.add_css_class('subset-offer')
            check=Gtk.CheckButton(valign=Gtk.Align.START)
            text=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=6,hexpand=True)
            badges=Gtk.Box(spacing=6)
            for feature,available in (('NR',offer.get('nr')),('MFG',offer.get('mfg'))):
                badge=Gtk.Box(spacing=4);badge.add_css_class('subset-badge');badge.add_css_class('available' if available else 'unavailable')
                badge.append(Gtk.Image(icon_name='object-select-symbolic' if available else 'window-close-symbolic',pixel_size=12))
                badge.append(label(feature+(' available' if available else ' unavailable'),'caption'))
                badges.append(badge)
            text.append(badges)
            reason=label(offer.get('reason',''),'');reason.set_wrap(True);reason.set_xalign(0);text.append(reason)
            games=[names.get(g) or Path(str(g)).name for g in offer.get('games',[])]
            listed=label(', '.join(games),'dim-label');listed.set_wrap(True);listed.set_xalign(0);text.append(listed)
            check.update_property([Gtk.AccessibleProperty.LABEL],['Also set up '+', '.join(games)])
            def toggled(button,offer=offer):
                chosen=review['_chosen_offers']
                if button.get_active() and offer not in chosen:chosen.append(offer)
                elif not button.get_active() and offer in chosen:chosen.remove(offer)
                flow.primary.set_sensitive(not self.options.demo and review.get('_split_ready',True) and bool(review.get('rows') or chosen))
            check.connect('toggled',toggled)
            card.append(check);card.append(text);box.append(card)
        return box

    def execute(self,review,*_legacy):
        """Stage 4: progress, then Done or Could not finish."""
        if self.options.demo or not review.get('_split_ready',True):return
        flow=self.operation_flow
        if review.get('kind') in ('rollback','restore-cleanup','operation','cleanup'):flow.show_working(flow.progress_verb+'…')
        else:flow.show_progress((len(review.get('rows',[])) or len(self.operation_games))+sum(len(o.get('games',[])) for o in review.get('_chosen_offers') or []))
        flow.rescan=True
        if review.get('kind') in ('engine','feature-update'):
            self.operation_executing=True;review['cancel_event']=self.operation_cancel
            # Close the cancellation window on the GTK thread before the engine's
            # final cancellation check. A late click must never promise an undo
            # after the feature transaction has already committed.
            def finalizing():
                ready=threading.Event()
                def finish_ui():
                    try:flow.finalizing()
                    finally:ready.set()
                    return False
                GLib.idle_add(finish_ui)
                ready.wait()
            review['on_finalizing']=finalizing
        def apply_with_files():
            path=self.service.execute(review) if review.get('rows') or not review.get('_chosen_offers') else None
            for offer in review.get('_chosen_offers') or []:
                if self.operation_cancel is not None and self.operation_cancel.is_set():break
                offer_review=offer['review']
                if offer_review.get('kind')=='engine':
                    offer_review['cancel_event']=review.get('cancel_event');offer_review['on_finalizing']=review.get('on_finalizing')
                path=self.service.execute(offer_review) or path
            if review.get('operation')=='install' and self.settings.get('manage_dlss_files',True) and not self.operation_cancel.is_set():
                try:
                    import runtime_updates
                    successful={str(plan['game'].root) for plan in review.get('plans',[]) if hasattr(plan.get('game'),'root')}
                    games=[game for game in self.operation_games if game['game'] in successful]
                    result=runtime_updates.manage(self.service.config,games) if games else {'updated_games':0,'skipped':[]}
                    ui.line('DLSS Files',f"{result['updated_games']} games updated")
                    for reason in result['skipped']:ui.line('DLSS skipped',reason)
                except Exception as exc:
                    # Feature installation succeeded; a failed optional network/file
                    # update must not masquerade as a failed feature installation.
                    ui.line('DLSS Files',f'No further file updates: {exc}')
            return path
        self.start('Applying changes',apply_with_files,self.completed)

    def completed(self,path,*_legacy):
        self.operation_cancel=None
        if self.review and self.review.get('save_defaults'):self.defaults_applied(self.review['save_defaults'])
        count=len(self.review.get('rows',[])) if self.review else 0
        self.log.append('Saved report: '+str(path))
        message=f'{count} game'+('s' if count!=1 else '')+' updated.'
        flow=getattr(self,'operation_flow',None)
        if count and flow and getattr(flow,'overlay_refresh_after_repair',False):
            runtime=self.runtime_api()
            def refresh_report():
                try:runtime.retry_installed_overlays(self.service.config)
                except (OSError,RuntimeError,ValueError) as error:
                    return f'{message} The overlay update still needs attention. {user_messages.friendly_error(str(error))}'
                return message
            self.start('Updating overlays',refresh_report,lambda result:self.finish_progress(True,result))
        else:
            self.finish_progress(True,message)

    def show_activity(self,*_):
        d,b,f=self.open_panel('Activity');text=Gtk.TextView(editable=False,monospace=True,wrap_mode=Gtk.WrapMode.WORD_CHAR);text.get_buffer().set_text('\n'.join(self.log) or 'No activity yet.');b.append(text);f.append(button('Close',lambda *_:d.close()))
    def show_settings(self,*_):
        # Game Mode has its own Settings page; the desktop dialog keeps native
        # DPI and would open tiny over a scaled couch layout.
        # libadwaita's native preferences dialog: section tabs on top, search,
        # adaptive on narrow windows. Changes apply immediately, as on Windows.
        if self.dialog:self.dialog.force_close() if hasattr(self.dialog,'force_close') else self.dialog.close()
        d=Adw.PreferencesDialog(title='Settings',search_enabled=True,content_width=940,content_height=660)
        d.add_css_class('forge-settings')
        self.dialog=d
        graphics=Adw.PreferencesGroup(title='Package',description='Restore original files before switching providers.')
        provider_keys=['skynizz','dlss-unlocked','y4my','feeder','vulkan-native','custom'];provider=safe_combo_row(title='Provider',model=Gtk.StringList.new(['Skynizz NR','DLSS-Unlocked','y4my Multipass','Feeder NR','Vulkan NR + Universal MFG · Experimental','Custom package']),selected=provider_keys.index(self.settings.get('runtime_provider',library_media.default_provider())) if self.settings.get('runtime_provider',library_media.default_provider()) in provider_keys else 0);graphics.add(provider)
        nr_path=Adw.EntryRow(title='Use your own NR DLL (optional)');nr_path.set_text(self.settings.get('nr_runtime',''));graphics.add(nr_path)
        experimental_vulkan=Adw.SwitchRow(title='Universal Experimental Vulkan',subtitle='Opt in to the profiled BG3/RDR2 native Vulkan package. Gameplay qualification remains experimental.',active=bool(self.settings.get('vulkan_experimental',False)))
        experimental_vulkan.connect('notify::active',lambda w,*_:self.save_overlay_preference('vulkan_experimental',w.get_active()));graphics.add(experimental_vulkan)
        # Adopting only: the Windows install's own files load through a Proton DLL override. Not yet runtime-verified.
        skynizz_proton=Adw.SwitchRow(title='Skynizz on Proton',subtitle='Skynizz NR and Universal MFG under Proton, and Adapt to Linux for games installed on Windows. Each game’s prerequisites are checked first.',active=self.settings.get('skynizz_proton',True) is True)
        graphics.add(skynizz_proton)
        defaults=Adw.PreferencesGroup(title='Install defaults',description='Changes to game files are reviewed before applying.')
        manage_files=Adw.SwitchRow(title='DLSS Files',subtitle='Update older DLSS files when installing features. Backups are kept for restoration.',active=self.settings.get('manage_dlss_files',True))
        defaults.add(manage_files)
        nr_launch=Adw.SwitchRow(title='Enable NR on launch',subtitle='Leave off to enable NR later from the overlay.',active=bool(self.settings.get('nr_on_launch',False)))
        nr_launch.connect('notify::active',lambda widget,*_:self.save_overlay_preference('nr_on_launch',widget.get_active()))
        defaults.add(nr_launch)
        modes=['nr-only','mfg-only','nr-mfg'];profile=safe_combo_row(title='Default Mode',model=Gtk.StringList.new(['NR Only','MFG Only','NR + MFG']),selected=modes.index(self.settings.get('default_profile','mfg-only')));defaults.add(profile)
        adopt=Adw.SwitchRow(title='Recognize Existing Features',subtitle='Allow updates to compatible installations from other tools.',active=self.settings['recognize_previous']);defaults.add(adopt)
        appearance=Adw.PreferencesGroup(title='Theme',description='Choose the look of rtxForge.')
        window_style=Adw.PreferencesGroup(title='Window',description='Shape and spacing for the desktop interface.')
        detached=Adw.SwitchRow(title='Separate Game Details window',subtitle='Off uses tabs in the main window. Game Mode stays embedded.',active=self.settings.get('separate_game_details',False))
        def details_preference(widget,*_):
            self.settings['separate_game_details']=widget.get_active()
            if not self.options.demo:library_media.save_settings(self.service.config,self.settings)
        detached.connect('notify::active',details_preference)
        window_style.add(detached)
        library_layout=Adw.PreferencesGroup(title='Library view',description='Choose how your desktop game collection is displayed.')
        compact=Adw.SwitchRow(title='Compact Header',subtitle='Keep more room for your games.',active=self.settings.get('compact_header',True))
        compact.connect('notify::active',lambda widget,*_: self.toggle_compact_header() if widget.get_active()!=self.settings.get('compact_header',True) else None)
        views=[
            'posters',
            'capsules',
            'list',
        ]

        original_library_view=self.settings.get(
            'library_view',
            'posters',
        )

        pending_library_view={
            'value':original_library_view,
        }

        layout_row=row(
            'Layout',
            'Preview updates live',
        )

        layout_selector=Adw.ToggleGroup(
            homogeneous=True,
            valign=Gtk.Align.CENTER,
        )
        layout_selector.add_css_class(
            'mode-selector'
        )

        for key,caption in (
            ('posters','Poster'),
            ('capsules','Wide Capsule'),
            ('list','List'),
        ):
            layout_selector.add(
                Adw.Toggle(
                    name=key,
                    label=caption,
                )
            )

        layout_selector.set_active_name(
            original_library_view
        )

        def preview_library_view(
            group,
            *_,
        ):
            key=group.get_active_name()

            if not key:
                return

            if pending_library_view['value']==key:
                return

            pending_library_view['value']=key
            control=self.view_buttons[key]
            control.set_active(True)
            self.view_changed(control,key)
            apply_soon()

            self.show_games(
                self.games,
                False,
            )

            if key!='list':
                self.resize_library_art(
                    self.settings.get(
                        'art_scale',
                        100,
                    )
                )

        layout_selector.connect(
            'notify::active-name',
            preview_library_view,
        )

        layout_row.add_suffix(
            layout_selector
        )

        library_layout.add(
            layout_row
        )

        # First in Gaming Mode, in the accent color until rtxForge is in Steam: that's how Gaming Mode opens it with a controller.
        steam_launcher=Adw.PreferencesGroup(title='Play from Steam',description='Add rtxForge to your Steam library to open it from Gaming Mode with a controller.')
        added=self.steam_shortcut_added()
        steam_shortcut=row('rtxForge is in Steam' if added else 'Add rtxForge to Steam','You review the shortcut and artwork first.')
        steam_action=button('Update Steam Shortcut' if added else 'Add to Steam',self.toggle_rtxforge_in_steam,None if added else 'suggested-action')
        steam_action.set_sensitive(not self.options.demo);steam_action.set_valign(Gtk.Align.CENTER)
        steam_shortcut.add_suffix(steam_action);steam_launcher.add(steam_shortcut)
        self.steam_shortcut_row=steam_shortcut;self.steam_shortcut_button=steam_action
        controls=Adw.PreferencesGroup(title='Startup',description='Choose what a controller opens from Desktop.')
        controller_options=Adw.PreferencesGroup(title='Controller',description='Navigation prompts in Gaming Mode.')
        scale_navigation=Adw.PreferencesGroup(title='Navigation',description='Size, navigation and button labels for both interfaces.')
        big_picture=safe_combo_row(title='Controller opens',subtitle='Use Desktop or the current native Game Mode interface.',model=Gtk.StringList.new(['Desktop','Game Mode']),selected=1 if self.settings.get('big_picture_ui',True) else 0)
        big_picture.connect('notify::selected',lambda widget,*_:self.set_big_picture_ui(widget.get_selected()==1))
        controls.add(big_picture)
        for key,title,keys,captions in [
            ('controller_glyphs','Controller Labels',['auto','xbox','playstation','nintendo','steam','generic'],['Automatic','Xbox','PlayStation','Nintendo','Steam Controller','Generic'])]:
            choice=safe_combo_row(title=title,model=Gtk.StringList.new(captions),selected=keys.index(self.settings.get(key,'auto')))
            def change_input(widget,*_,key=key,keys=keys):
                global COUCH_MODE
                self.settings[key]=keys[widget.get_selected()]
                COUCH_MODE=self.settings.get('input_mode','auto') if self.settings.get('big_picture_ui',True) else 'desktop'
                if not self.options.demo:library_media.save_settings(self.service.config,self.settings)
                if key=='input_mode':self.toast('Input mode saved. Restart to rebuild all menu controls.')
            choice.connect('notify::selected',change_input);controller_options.add(choice)
        for key,title,keys,captions in [
            ('controller_hints','Controller Hints',['always','auto'],['Always visible','Hide when idle'])]:
            choice=safe_combo_row(title=title,model=Gtk.StringList.new(captions),selected=keys.index(self.settings.get(key,library_media.DEFAULTS[key])))
            choice.connect('notify::selected',lambda widget,*_,key=key,keys=keys:self.set_display_preference(key,keys[widget.get_selected()]))
            target=controller_options if key=='controller_hints' else scale_navigation
            target.add(choice)
        controller_options.add(row('Controller Navigation','D-pad / stick: focus · South: activate · East: back · North: library · Start: menu · View/Select: settings · Bumpers: tab'))
        settings_saved={'value':False}

        def restore_library_preview(*_):
            if settings_saved['value']:
                return

            current_view=self.settings.get(
                'library_view',
                'posters',
            )

            if current_view!=original_library_view:
                control=self.view_buttons[original_library_view]
                control.set_active(True)
                self.view_changed(control,original_library_view)

                self.show_games(
                    self.games,
                    False,
                )

        d.connect(
            'close-request' if isinstance(d,ResizablePanelWindow) else 'closed',
            lambda *_:(
                restore_library_preview(),
                False,
            )[1],
        )

        corner_keys=['system','rounded','square']
        corners=Adw.ComboRow(title='Corners',subtitle='System uses native window decoration. Square also flattens custom cards and controls.',model=Gtk.StringList.new(['System','Rounded','Square']),selected=corner_keys.index(self.settings.get('corner_style','system')))
        def change_corners(widget,*_):
            value=corner_keys[widget.get_selected()]
            self.settings['corner_style']=value
            apply_corner_style(value)
            self.queue_draw()
            if not self.options.demo:library_media.save_settings(self.service.config,self.settings)
        corners.connect('notify::selected',change_corners);window_style.add(corners);window_style.add(compact)

        def change_theme(value):
            global THEME_MODE
            THEME_MODE=value
            self.settings['theme']=THEME_MODE
            dark=THEME_MODE!='light'
            self.settings['dark']=dark
            Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK if dark else Adw.ColorScheme.FORCE_LIGHT)
            apply_neutral_palette()
            if not self.options.demo:
                saved=library_media.load_settings(self.service.config)
                saved['dark']=dark
                saved['theme']=THEME_MODE
                library_media.save_settings(self.service.config,saved)
        from overlay_layouts import ThemePicker
        theme_selector=ThemePicker(self.settings.get('theme') or ('dark' if self.settings['dark'] else 'light'),
                                  change_theme, modes=('light','dark','night'))
        appearance.add(Adw.PreferencesRow(child=theme_selector))
        import native_game_mode_appearance
        from game_mode_appearance import ACCENT_CHOICES
        sources, captions=zip(*ACCENT_CHOICES)
        accent_source=Adw.ComboRow(title='Accent',model=Gtk.StringList.new(captions),
                                   selected=sources.index(self.settings['desktop_accent_source']))
        appearance.add(accent_source)
        rgba=Gdk.RGBA(); rgba.parse(self.settings['desktop_accent_color'])
        chooser=Gtk.ColorDialogButton(dialog=Gtk.ColorDialog(title='Custom accent color',with_alpha=False),
                                      rgba=rgba,valign=Gtk.Align.CENTER)
        custom_accent=Adw.ActionRow(title='Custom accent color',visible=self.settings['desktop_accent_source']=='custom')
        custom_accent.add_suffix(chooser)
        appearance.add(custom_accent)
        def change_accent(key,value):
            global DESKTOP_ACCENT_SOURCE, DESKTOP_CUSTOM_ACCENT
            self.settings[key]=value
            DESKTOP_ACCENT_SOURCE=self.settings['desktop_accent_source']
            DESKTOP_CUSTOM_ACCENT=self.settings['desktop_accent_color']
            custom_accent.set_visible(DESKTOP_ACCENT_SOURCE=='custom')
            apply_brand_accent()
            if not self.options.demo:
                saved=library_media.load_settings(self.service.config)
                saved[key]=value
                library_media.save_settings(self.service.config,saved)
        accent_source.connect('notify::selected',lambda control,*_:change_accent('desktop_accent_source',sources[control.get_selected()]))
        chooser.connect('notify::rgba',lambda control,*_:change_accent('desktop_accent_color',native_game_mode_appearance.color_hex(control.get_rgba())))
        game_mode_appearance_groups=native_game_mode_appearance.build(self)

        glyphs=Adw.SwitchRow(title='Button Icons',subtitle='Show action icons beside button labels.',active=self.settings.get('button_glyphs',True))
        def change_glyphs(widget,*_):
            value=widget.get_active();self.settings['button_glyphs']=value;set_button_glyphs(value)
            if not self.options.demo:
                saved=library_media.load_settings(self.service.config);saved['button_glyphs']=value
                library_media.save_settings(self.service.config,saved)
        glyphs.connect('notify::active',change_glyphs);appearance.add(glyphs)
        artwork=Adw.PreferencesGroup(title='Artwork and game information',description='Your Steam poster, capsule, and hero images take priority.')
        art=Adw.SwitchRow(title='Download Missing Artwork',subtitle='Use SteamGridDB and Steam when local images are unavailable.',active=self.settings['online_art']);artwork.add(art)
        metadata=Adw.SwitchRow(title='Download Game Information',subtitle='Descriptions, developers, and release dates from Steam.',active=self.settings['steam_metadata']);artwork.add(metadata)
        refresh=row('Refresh Artwork','Cached images remain available offline.');refresh_button=button('Refresh',lambda *_:self.fetch_media(True));refresh_button.set_valign(Gtk.Align.CENTER);refresh.add_suffix(refresh_button);artwork.add(refresh)
        timeout=Gtk.SpinButton.new_with_range(5,30,1);timeout.set_value(self.settings.get('network_timeout',10));timeout.set_valign(Gtk.Align.CENTER);item=row('Download Timeout','Seconds per request');item.add_suffix(timeout);artwork.add(item)
        steam_artwork=Adw.PreferencesGroup(title='Steam integration',description='Choose the Steam account and manage artwork for your game library.')
        for title,subtitle,caption,fn in [
            ('Steam Artwork Profile','Choose which local Steam account receives artwork.','Choose',self.choose_steam_artwork_profile),
            ('Sync Artwork to Steam','Review and sync artwork for your library.','Sync',self.sync_steam_artwork),
            ('SteamGridDB','Connect your account to browse custom artwork.','Connect',self.show_steamgrid_connection)]:
            item=row(title,subtitle);action=button(caption,fn);action.set_valign(Gtk.Align.CENTER);item.add_suffix(action);steam_artwork.add(item)
        system=Adw.PreferencesGroup(title='Hardware');host=self.hardware_info or {}
        for title,key in [('Graphics Card','gpu'),('Driver','driver'),('Video Memory','vram'),('Processor','cpu'),('Architecture','architecture')]:
            if host.get(key):system.add(row(title,host[key]))
        system.add(row('Compatibility',host.get('reason','Not checked')))
        app=Adw.PreferencesGroup(title='App and updates');app.add(row('rtxForge',f'Version {APP_VERSION}'))
        item=row('Report a bug','Choose games, say what happened and review a redacted ZIP before anything is saved.')
        action=icon_button('Bug Report','dialog-warning-symbolic',self.show_reports);action.set_valign(Gtk.Align.CENTER);item.add_suffix(action);app.add(item)

        import app_update
        if app_update.supported():
            automatic=Gtk.Switch(active=self.settings.get('auto_update',True),valign=Gtk.Align.CENTER)
            automatic.connect('notify::active',lambda widget,*_:self.set_auto_update(widget.get_active()))
            item=row('Automatic updates','Download in the background and install when you close. Close games before installation.')
            item.add_suffix(automatic);app.add(item)
            item=row(
                'Application Update',
                self.app_update_status
            )
            action=button(
                'Restart to Update' if self.pending_app_update else 'Check for Updates',
                self.check_app_update
            )
            action.set_valign(Gtk.Align.CENTER)
            item.add_suffix(action)
            app.add(item)

        if os.environ.get('APPIMAGE'):
            item=row(
                'Desktop Installation',
                'Re-register this AppImage in the application menu.'
            )
            action=button(
                'Reinstall App Menu',
                self.install_desktop
            )
            action.set_valign(Gtk.Align.CENTER)
            item.add_suffix(action)
            app.add(item)
        overlay_groups=self.overlay_settings_groups()
        global_groups=self.global_settings_groups()
        app_storage=Adw.PreferencesGroup(title='App storage',description='Downloads and restore backups kept by rtxForge.')
        item=row('Clean Up Downloads','Review unused package and DLSS downloads. Restore backups and settings are never removed.')
        action=button('Review',lambda *_:self.review_storage());action.set_valign(Gtk.Align.CENTER);action.set_sensitive(self.runtime_api() is not None)
        item.add_suffix(action);app_storage.add(item)
        recovery=Adw.PreferencesGroup(title='Restore',description='Restore original files and clean up older installs.')
        library_reports=Adw.PreferencesGroup(title='Reports')
        removed_count=len(self.settings.get('removed_games') or [])
        item=row('Removed Games',f'{removed_count} game'+('s' if removed_count!=1 else '')+' hidden from the library. Their files were never changed.')
        action=button('Restore All',self.restore_removed_games);action.set_valign(Gtk.Align.CENTER);action.set_sensitive(bool(removed_count))
        item.add_suffix(action);library_reports.add(item)
        item=row('Library Reports','View test notes and export a support report.');action=button('Open',self.show_reports);action.set_valign(Gtk.Align.CENTER);item.add_suffix(action);library_reports.add(item)
        for title,subtitle,caption,fn in [('Previous Changes','Browse available recovery records.','Browse',lambda *_:self.show_undo()),('Old NR Files','Review legacy files before removal.','Review',lambda *_:self.show_cleanup())]:
            item=row(title,subtitle);action=button(caption,fn);action.set_valign(Gtk.Align.CENTER);item.add_suffix(action);recovery.add(item)
        icons={'Game Features':'video-display-symbolic','Overlay':'view-reveal-symbolic',
               'Appearance':'applications-graphics-symbolic','Library':'input-gaming-symbolic',
               'Game Mode':'input-gaming-symbolic','System':'computer-symbolic',
               'Recovery':'edit-undo-symbolic','About':'help-about-symbolic'}
        sections={
            'Appearance':[appearance,window_style],
            'Library':[library_layout,artwork,steam_artwork,library_reports],
            'Game Features':[graphics,defaults,*global_groups],
            'Game Mode':[*game_mode_appearance_groups,controls,controller_options,steam_launcher],
            'Overlay':[overlay_groups[1],overlay_groups[0],*overlay_groups[2:]],
            'About':[app],
            'System':[system],
            'Recovery':[app_storage,recovery],
        }
        navigation=(
            ('General', ('Appearance','Library','Game Features')),
            ('Interfaces', ('Game Mode','Overlay')),
            ('App & support', ('System','Recovery','About')),
        )
        index=Adw.PreferencesPage(title='Settings')
        d.add(index)
        self.settings_pages={}
        for title,destinations in navigation:
            category=Adw.PreferencesGroup(title=title)
            index.add(category)
            for section in destinations:
                page=Adw.PreferencesPage(title=section,name=section)
                for group in sections[section]:
                    page.add(group)
                toolbar=Adw.ToolbarView(content=page)
                toolbar.add_top_bar(Adw.HeaderBar())
                destination=Adw.NavigationPage(title=section,child=toolbar)
                self.settings_pages[section]=destination
                item=Adw.ActionRow(title=section,activatable=True)
                item.add_prefix(Gtk.Image(icon_name=icons[section]))
                item.add_suffix(Gtk.Image(icon_name='go-next-symbolic'))
                item.connect('activated',lambda _row,target=destination:d.push_subpage(target))
                category.add(item)
        def save(*_):
            selected_provider=provider_keys[provider.get_selected()];selected_mode=modes[profile.get_selected()]
            if selected_provider=='y4my' and selected_mode=='nr-only':self.toast('NR Only requires DLSS-Unlocked.');return False
            settings_saved['value']=True
            self.settings.update(manage_dlss_files=manage_files.get_active(),runtime_provider=selected_provider,nr_runtime=nr_path.get_text().strip(),default_profile=selected_mode,library_view=pending_library_view['value'],dark=self.settings.get('theme')!='light',online_art=art.get_active(),steam_metadata=metadata.get_active(),network_timeout=timeout.get_value_as_int(),recognize_previous=adopt.get_active(),skynizz_proton=skynizz_proton.get_active())
            self.nr_only.set_enabled(selected_provider in ('skynizz','dlss-unlocked','custom'))
            self.profile_group.set_active_name(selected_mode)
            Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK if self.settings['dark'] else Adw.ColorScheme.FORCE_LIGHT)
            apply_neutral_palette()
            self.view_buttons[self.settings['library_view']].set_active(True)
            if self.options.demo:self.show_games(self.games,False);return False
            art_changed=(saved_art['online'],saved_art['metadata'])!=(art.get_active(),metadata.get_active())
            saved_art.update(online=art.get_active(),metadata=metadata.get_active())
            library_media.save_settings(self.service.config,self.settings)
            self.show_games(self.games,False)
            if art_changed:self.fetch_media()
            return False
        saved_art={'online':art.get_active(),'metadata':metadata.get_active()}
        pending_apply={'id':0}
        def apply_soon(*_):
            # Coalesce quick changes (typing a path, spinning a value) into one save.
            if pending_apply['id']:GLib.source_remove(pending_apply['id'])
            def run():
                pending_apply['id']=0;save();return False
            pending_apply['id']=GLib.timeout_add(350,run)
        for widget,signal in ((provider,'notify::selected'),(profile,'notify::selected'),(nr_path,'changed'),(manage_files,'notify::active'),
                              (adopt,'notify::active'),(art,'notify::active'),(metadata,'notify::active'),(timeout,'value-changed'),
                              (skynizz_proton,'notify::active')):
            widget.connect(signal,apply_soon)
        def closed(*_):
            if pending_apply['id']:GLib.source_remove(pending_apply['id']);pending_apply['id']=0;save()
            if self.dialog is d:self.dialog=None
        d.connect('closed',closed)
        d.present(self)
    def set_auto_update(self,value):
        self.settings['auto_update']=bool(value)
        if not self.options.demo:library_media.save_settings(self.service.config,self.settings)
        if value:self.app_update_next_check=0

    def poll_app_update(self,manual=False):
        import app_update
        if (self.options.demo or not app_update.supported() or self.app_update_running
                or self.app_update_applying or self.busy or self.pending_app_update):return True
        if not manual and (not self.settings.get('auto_update',True) or time.monotonic()<self.app_update_next_check):return True
        self.app_update_running=True
        self.app_update_next_check=time.monotonic()+6*3600
        if manual:self.toast('Checking and downloading updates…')
        def done(info,path,error):
            self.app_update_running=False
            if error:
                self.app_update_next_check=time.monotonic()+1800
                self.app_update_status='Update check failed. Try again when you’re online.'
                self.log.append('App update: '+str(error))
                if manual:self.toast(str(error))
            elif path:
                self.pending_app_update=(info,path)
                self.app_update_status='Update ready. Installs when you close, or restart now.'
                notice=Adw.Toast.new(self.app_update_status);notice.set_button_label('Restart')
                notice.connect('button-clicked',lambda *_:self.apply_pending_app_update(True))
                self.overlay.add_toast(notice)
            elif manual:self.toast('rtxForge is up to date.')
            return False
        def work():
            self.activity_line.begin('app-update','update_check')
            try:
                info=app_update.check()
                if info['available']:self.activity_line.progress('app-update','Downloading the rtxForge update')
                path=app_update.stage(info) if info['available'] else None
                GLib.idle_add(done,info,path,None)
            except Exception as error:GLib.idle_add(done,None,None,str(error))
            finally:self.activity_line.end('app-update')
        threading.Thread(target=work,daemon=True,name='app-update').start()
        return True

    def check_app_update(self,*_):
        import app_update
        if self.pending_app_update:self.apply_pending_app_update(True)
        elif not app_update.supported():self.toast('Use the packaged app to install application updates.')
        else:self.poll_app_update(True)

    def apply_pending_app_update(self,restart=False):
        import app_update
        if not self.pending_app_update or self.app_update_applying:return
        if self.busy:self.toast('Finish the current operation before updating.');return
        self.app_update_applying=True
        self.busy=True;self.task_kind='app-update';self.started=time.monotonic()
        self.show_operation_status('Installing application update');self.controls()
        info,path=self.pending_app_update
        game_mode=self.input_stack.get_visible_child_name()=='couch'
        def done(error):
            self.app_update_applying=False
            self.busy=False;self.task_kind='';self.hide_operation_status();self.controls()
            if error:
                self.log.append('Update postponed: '+str(error))
                self.toast('Update postponed: '+str(error))
                if restart:return False
            elif restart:
                try:app_update.restart(game_mode=game_mode)
                except Exception as failure:
                    self.toast('Update installed. Reopen rtxForge: '+str(failure));return False
            self.app_update_close_allowed=True
            self.close()
            return False
        def work():
            try:
                engine=__import__('engine_bridge').module(self.service.config)
                for game in self.games:
                    if engine._running_processes_under_root(Path(game['game'])):
                        raise RuntimeError('Close running games before updating rtxForge.')
                app_update.apply(info,path)
                GLib.idle_add(done,None)
            except Exception as error:GLib.idle_add(done,str(error))
        threading.Thread(target=work,daemon=True,name='apply-app-update').start()

    def install_desktop(self,*_):
        import desktop_install
        self.start(
            'Installing desktop app',
            desktop_install.install,
            lambda _:self.toast(
                'rtxForge installed in your app menu. '
                'This build is now the default.'
            ),
        )

    def show_undo(self):
        if self.options.demo:
            d,b,f=self.open_panel('Undo previous changes');b.append(label('Your install and uninstall backups will appear here.'));return
        self.start('Finding previous changes',self.service.recoveries,self.undo_loaded)
    def undo_loaded(self,records):
        d,b,f=self.open_panel('Undo previous changes');g=self.review_list();b.append(g)
        for record in records:
            item=self.review_entry(record['name'],record['detail'],self.review_game(record['name'],record.get('game')),'Backup');item.add_suffix(button('Review',lambda _,r=record:self.review_recovery(r)));g.append(item)
        if not records:b.append(label('No recorded changes yet.'))
    def review_recovery(self,record):
        flow=self.new_operation_flow('recovery',[])
        flow.show_working('Checking the recorded changes…',cancellable=True)
        self.start('Checking restore',lambda:self.service.review_recovery(record),lambda review:None if flow.closed else self.action_ready(review))

    def show_cleanup(self):
        if self.options.demo:return
        flow=self.new_operation_flow('cleanup',[])
        flow.show_working('Checking global cleanup candidates…',cancellable=True)
        self.start('Scanning old NR files',self.service.review_cleanup,lambda review:None if flow.closed else self.action_ready(review))
    def capture(self,name):
        """Capture a rendered GTK widget without assuming a node exists."""

        widget=self

        if isinstance(self.dialog,ResizablePanelWindow) and self.dialog.get_mapped():
            widget=self.dialog

        width=max(
            1,
            widget.get_width(),
        )

        height=max(
            1,
            widget.get_height(),
        )

        if (
            not widget.get_mapped()
            or width<=1
            or height<=1
        ):
            return None

        # WidgetPaintable is GTK4's observation mechanism for widget
        # contents. Freeze its current image before building our snapshot;
        # this is considerably safer than assuming the live paintable has
        # already emitted render nodes during the current frame.
        paint=Gtk.WidgetPaintable.new(
            widget
        )

        image=paint.get_current_image()

        if image is None:
            return None

        snapshot=Gtk.Snapshot()

        image.snapshot(
            snapshot,
            float(width),
            float(height),
        )

        node=snapshot.to_node()

        # GTK explicitly allows a snapshot to contain no render node.
        # Treat that as "frame not ready" rather than a fatal TypeError.
        if node is None:
            return None

        native=widget.get_native()

        if native is None:
            return None

        renderer=native.get_renderer()

        if renderer is None:
            return None

        rect=Graphene.Rect()
        rect.init(
            0,
            0,
            width,
            height,
        )

        texture=renderer.render_texture(
            node,
            rect,
        )

        output=ROOT/'dist'/name

        output.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        texture.save_to_png(
            str(output)
        )

        return output


    def capture_when_ready(
        self,
        name,
        continuation,
        attempt=0,
    ):
        """Retry screenshot capture across frames instead of crashing."""

        try:
            output=self.capture(
                name
            )

            if output is not None:
                print(
                    f'SCREENSHOT: {output}',
                    flush=True,
                )

                GLib.timeout_add(
                    180,
                    continuation,
                )

                return False

            if attempt>=30:
                raise RuntimeError(
                    'GTK did not produce a renderable screenshot '
                    f'after 30 attempts: {name}'
                )

            self.queue_draw()

            GLib.timeout_add(
                120,
                lambda:self.capture_when_ready(
                    name,
                    continuation,
                    attempt+1,
                ),
            )

        except Exception:
            traceback.print_exc()
            self.get_application().exit_code=1
            self.get_application().quit()

        return False


    def resize_smoke_startup(self):
        """Visual regression test for adaptive Library resizing."""

        try:
            self._resize_smoke_results={}
            self._resize_smoke_target_width=1160
            self._resize_smoke_target_height=820

            output_dir=ROOT/'dist'/'resize-smoke'
            output_dir.mkdir(
                parents=True,
                exist_ok=True,
            )

            # Do not let stale screenshots masquerade as a successful run.
            for old in output_dir.glob(
                '*.png'
            ):
                old.unlink()

            print(
                'RESIZE-SMOKE: starting six-state visual test',
                flush=True,
            )

            self.unmaximize()

            self.set_default_size(
                self._resize_smoke_target_width,
                self._resize_smoke_target_height,
            )

            self.view_buttons[
                'posters'
            ].set_active(
                True
            )

            self.update_library_spacing()

            GLib.timeout_add(
                900,
                self._resize_smoke_poster_normal,
            )

        except Exception:
            traceback.print_exc()
            self.get_application().exit_code=1
            self.get_application().quit()

        return False


    def _resize_smoke_state(
        self,
        label,
        expected_slots,
        continuation,
    ):
        """Validate geometry and capture the current allocation."""

        self.update_library_spacing()

        window_width=self.get_width()
        window_height=self.get_height()

        hadj=self.library_scroll.get_hadjustment()

        viewport_width=(
            int(
                round(
                    hadj.get_page_size()
                )
            )
            if hadj is not None
            else 0
        )

        min_slots=(
            self.flow.get_min_children_per_line()
        )

        max_slots=(
            self.flow.get_max_children_per_line()
        )

        expected_slots=max_slots
        if not 3<=min_slots<=9:
            raise AssertionError(
                f'{label}: min slots {min_slots}, '
                f'expected {expected_slots}'
            )

        if max_slots!=expected_slots:
            raise AssertionError(
                f'{label}: max slots {max_slots}, '
                f'expected {expected_slots}'
            )

        visible=[
            entry
            for entry in self.cards.values()
            if (
                entry.get(
                    'wrapper'
                ) is not None
                and entry[
                    'wrapper'
                ].get_visible()
            )
        ]

        if not visible:
            raise AssertionError(
                f'{label}: no visible Library cards'
            )

        card_width=visible[
            0
        ][
            'widget'
        ].get_size_request()[0]

        dimensions={(entry['widget'].get_width(), entry['widget'].get_height())
                    for entry in visible}
        if len(dimensions)!=1:
            raise AssertionError(f'{label}: unequal allocated cards: {dimensions}')
        # get_width excludes CSS borders; wrapper allocation includes them.
        for entry in visible + list(getattr(self, 'ghost_slots', [])):
            allocated=entry['wrapper'].get_width()
            if allocated != card_width:
                raise AssertionError(
                    f'{label}: allocated slot {allocated}px != requested {card_width}px')
        last=visible[min(expected_slots,len(visible))-1]['wrapper']
        ok,bounds=last.compute_bounds(self.library_scroll)
        if not ok or abs(bounds.get_x()+bounds.get_width()-(viewport_width-16))>1:
            raise AssertionError(f'{label}: final slot does not meet the viewport inset: slots={max_slots}, viewport={viewport_width}, x={bounds.get_x()}, width={bounds.get_width()}')

        self._resize_smoke_results[
            label
        ]={
            'window_width':window_width,
            'window_height':window_height,
            'viewport_width':viewport_width,
            'card_width':card_width,
            'slots':max_slots,
        }

        print(
            (
                f'RESIZE-SMOKE: {label}: '
                f'window={window_width}x{window_height}, '
                f'viewport={viewport_width}, '
                f'slots={max_slots}, '
                f'card={card_width}px'
            ),
            flush=True,
        )

        filename=(
            f'resize-smoke/'
            f'{label}-'
            f'w{window_width}-'
            f'viewport{viewport_width}-'
            f'card{card_width}.png'
        )

        self.capture_when_ready(
            filename,
            continuation,
        )

        return False


    # --------------------------------------------------------
    # POSTER:
    # normal -> maximize -> restored
    # --------------------------------------------------------

    def _resize_smoke_poster_normal(self):
        try:
            return self._resize_smoke_state(
                '01-poster-normal',
                7,
                self._resize_smoke_poster_maximize,
            )
        except Exception:
            traceback.print_exc()
            self.get_application().exit_code=1
            self.get_application().quit()

        return False


    def _resize_smoke_poster_maximize(self):
        normal=self._resize_smoke_results.get(
            '01-poster-normal',
            {},
        )

        normal_width=int(
            normal.get(
                'window_width',
                0,
            )
        )

        sanity_limit=(
            self._resize_smoke_target_width
            + 500
        )

        if normal_width>sanity_limit:
            print(
                (
                    'FAIL-SAFE: initial Library window is already '
                    f'{normal_width}px wide; expected roughly '
                    f'{self._resize_smoke_target_width}px. '
                    'Keeping the first screenshot and refusing to '
                    'maximize a known-bad layout.'
                ),
                flush=True,
            )

            self.get_application().exit_code=1
            self.get_application().quit()

            return False

        self.maximize()

        GLib.timeout_add(
            1100,
            self._resize_smoke_poster_maximized,
        )

        return False


    def _resize_smoke_poster_maximized(self):
        try:
            return self._resize_smoke_state(
                '02-poster-maximized',
                7,
                self._resize_smoke_poster_restore,
            )
        except Exception:
            traceback.print_exc()
            self.get_application().exit_code=1
            self.get_application().quit()

        return False


    def _resize_smoke_poster_restore(self):
        self.unmaximize()

        self.set_default_size(
            self._resize_smoke_target_width,
            self._resize_smoke_target_height,
        )

        GLib.timeout_add(
            1100,
            self._resize_smoke_poster_restored,
        )

        return False


    def _resize_smoke_poster_restored(self):
        try:
            current=self.get_width()

            maximized=self._resize_smoke_results[
                '02-poster-maximized'
            ][
                'window_width'
            ]

            if (
                maximized-current
                < 32
            ):
                raise AssertionError(
                    'Poster window failed to shrink after maximize: '
                    f'max={maximized}px restored={current}px'
                )

            return self._resize_smoke_state(
                '03-poster-restored',
                7,
                self._resize_smoke_capsule_normal,
            )

        except Exception:
            traceback.print_exc()
            self.get_application().exit_code=1
            self.get_application().quit()

        return False


    # --------------------------------------------------------
    # WIDE CAPSULE:
    # normal -> maximize -> restored
    # --------------------------------------------------------

    def _resize_smoke_capsule_normal(self):
        try:
            self.view_buttons[
                'capsules'
            ].set_active(
                True
            )

            self.update_library_spacing()

            GLib.timeout_add(
                700,
                self._resize_smoke_capsule_normal_capture,
            )

        except Exception:
            traceback.print_exc()
            self.get_application().exit_code=1
            self.get_application().quit()

        return False


    def _resize_smoke_capsule_normal_capture(self):
        try:
            return self._resize_smoke_state(
                '04-capsule-normal',
                6,
                self._resize_smoke_capsule_maximize,
            )
        except Exception:
            traceback.print_exc()
            self.get_application().exit_code=1
            self.get_application().quit()

        return False


    def _resize_smoke_capsule_maximize(self):
        self.maximize()

        GLib.timeout_add(
            1100,
            self._resize_smoke_capsule_maximized,
        )

        return False


    def _resize_smoke_capsule_maximized(self):
        try:
            return self._resize_smoke_state(
                '05-capsule-maximized',
                6,
                self._resize_smoke_capsule_restore,
            )
        except Exception:
            traceback.print_exc()
            self.get_application().exit_code=1
            self.get_application().quit()

        return False


    def _resize_smoke_capsule_restore(self):
        self.unmaximize()

        self.set_default_size(
            self._resize_smoke_target_width,
            self._resize_smoke_target_height,
        )

        GLib.timeout_add(
            1100,
            self._resize_smoke_capsule_restored,
        )

        return False


    def _resize_smoke_capsule_restored(self):
        try:
            current=self.get_width()

            maximized=self._resize_smoke_results[
                '05-capsule-maximized'
            ][
                'window_width'
            ]

            if (
                maximized-current
                < 32
            ):
                raise AssertionError(
                    'Wide Capsule window failed to shrink after maximize: '
                    f'max={maximized}px restored={current}px'
                )

            return self._resize_smoke_state(
                '06-capsule-restored',
                6,
                self._resize_smoke_complete,
            )

        except Exception:
            traceback.print_exc()
            self.get_application().exit_code=1
            self.get_application().quit()

        return False


    def _resize_smoke_complete(self):
        try:
            results=self._resize_smoke_results

            # In addition to window shrinkability, prove the actual cards
            # responded in both directions.
            for prefix in (
                'poster',
                'capsule',
            ):
                normal=results[
                    (
                        '01-poster-normal'
                        if prefix=='poster'
                        else '04-capsule-normal'
                    )
                ]

                maximum=results[
                    (
                        '02-poster-maximized'
                        if prefix=='poster'
                        else '05-capsule-maximized'
                    )
                ]

                restored=results[
                    (
                        '03-poster-restored'
                        if prefix=='poster'
                        else '06-capsule-restored'
                    )
                ]

                if maximum['slots']<normal['slots']:
                    raise AssertionError(f'{prefix}: density decreased in a wider viewport')
                if (restored['slots'],restored['card_width']) != (normal['slots'],normal['card_width']):
                    raise AssertionError(f'{prefix}: restored geometry differs from normal')

            print(
                '',
                flush=True,
            )

            print(
                'PASS: live resize expanded and contracted both galleries.',
                flush=True,
            )

            print(
                'SCREENSHOTS: dist/resize-smoke/',
                flush=True,
            )

            print(
                '',
                flush=True,
            )

            for key,value in results.items():
                print(
                    (
                        f'  {key}: '
                        f'window={value["window_width"]}, '
                        f'viewport={value["viewport_width"]}, '
                        f'card={value["card_width"]}, '
                        f'slots={value["slots"]}'
                    ),
                    flush=True,
                )

        except Exception:
            traceback.print_exc()
            self.get_application().exit_code=1

        self.get_application().quit()

        return False


    def library_state_smoke_ready(self):
        print(
            '',
            flush=True,
        )
        print(
            'LIBRARY STATE SMOKE READY',
            flush=True,
        )
        print(
            '  Each title has: Installed / Available / '
            'Blocked / Installed+Blocked',
            flush=True,
        )
        print(
            '  Report pills exercise: WORKING / UNTESTED / '
            'PROBLEM / BENCH',
            flush=True,
        )
        print(
            '  This mode is write-disabled.',
            flush=True,
        )
        print(
            '',
            flush=True,
        )

        self.toast(
            'Library state smoke · write-disabled'
        )

        return False


    def live_smoke_startup(self):
        """Open the real write-disabled Progress -> Done path."""
        try:
            rows=list(self.games[:3])

            if not rows:
                raise RuntimeError(
                    'Live Smoke has no demo games available.'
                )

            self.launch_action(
                'install',
                targets=rows,
            )

        except Exception:
            traceback.print_exc()
            self.get_application().exit_code=1
            self.get_application().quit()

        return False

    def smoke_library(self):
        try:
            assert (
                self.reset_all.text_label.get_text()
                == 'Reset'
            )

            assert hasattr(
                self,
                'dashboard_icon',
            )

            assert hasattr(
                self,
                'operation_revealer',
            )

            # Manual Library artwork sizing has been removed.
            assert not hasattr(
                self,
                'library_size_scale',
            )

            def viewport_width():
                hadj=self.library_scroll.get_hadjustment()

                width=(
                    int(
                        round(
                            hadj.get_page_size()
                        )
                    )
                    if hadj is not None
                    else 0
                )

                if width<=1:
                    width=self.library_scroll.get_width()

                    vscroll=self.library_scroll.get_vscrollbar()

                    if (
                        vscroll is not None
                        and vscroll.get_visible()
                        and vscroll.get_width()>0
                    ):
                        width=max(
                            1,
                            width-vscroll.get_width(),
                        )

                return width

            def assert_gallery_contract(
                view,
                slots,
            ):
                assert (
                    self.settings.get(
                        'library_view'
                    )
                    == view
                )

                # This smoke helper switches views synchronously. Let GTK allocate
                # the new gallery before asserting its responsive geometry.
                settle=GLib.MainLoop()
                GLib.timeout_add(120,lambda:(settle.quit(),False)[1])
                settle.run()
                assert viewport_width()>1, 'Smoke gallery was not allocated'
                self.update_library_spacing()
                slots=self.flow.get_max_children_per_line()

                assert (
                    self.flow.get_min_children_per_line()
                    == slots
                )

                assert (
                    self.flow.get_max_children_per_line()
                    == slots
                )

                # Pages keep one centered column: 3% side margins, at least 16 px.
                assert (
                    self.flow.get_margin_start()
                    >= 16
                )

                assert (
                    self.flow.get_margin_end()
                    == self.flow.get_margin_start()
                )

                assert (
                    self.flow.get_column_spacing()
                    >= 0
                )

                assert (
                    self.flow.get_row_spacing()
                    == 16
                )

                assert not self.flow.get_hexpand()

                assert (
                    self.flow.get_halign()
                    == Gtk.Align.START
                )

                visible=[
                    entry
                    for entry in self.cards.values()
                    if (
                        entry.get(
                            'wrapper'
                        ) is not None
                        and entry[
                            'wrapper'
                        ].get_visible()
                    )
                ]

                expected_ghosts=(
                    (
                        slots
                        - (
                            len(visible)
                            % slots
                        )
                    )
                    % slots
                    if visible
                    else 0
                )

                ghosts=list(
                    getattr(
                        self,
                        'ghost_slots',
                        [],
                    )
                )

                assert (
                    len(ghosts)
                    == expected_ghosts
                )

                for ghost in ghosts:
                    assert 'data' not in ghost
                    assert 'check' not in ghost
                    assert 'click' not in ghost

                layout_entries=(
                    visible
                    + ghosts
                )

                if layout_entries:
                    assert (
                        len(layout_entries)
                        % slots
                        == 0
                    )

                    widths=[
                        entry[
                            'widget'
                        ].get_size_request()[0]
                        for entry in layout_entries
                    ]

                    assert len(set(widths))==1

                    first_row=layout_entries[
                        :slots
                    ]

                    card_width=widths[0]

                    occupied=(
                        card_width
                        * slots
                        + (
                            self.flow.get_column_spacing()
                            * (
                                slots-1
                            )
                        )
                        + sum(
                            entry[
                                'wrapper'
                            ].get_margin_start()
                            for entry in first_row
                        )
                    )

                    flow_width=(
                        self.flow.get_size_request()[0]
                    )

                    assert (
                        occupied
                        == flow_width
                    )

                    assert (
                        flow_width
                        <= max(
                            1,
                            viewport_width()-32,
                        )
                    )

            # Poster is permanently seven visual slots.
            self.settings[
                'library_view'
            ]='posters'

            self.show_games(
                list(
                    self.games
                ),
                False,
            )

            assert_gallery_contract(
                'posters',
                7,
            )

            # Wide Capsule is permanently six visual slots.
            self.settings[
                'library_view'
            ]='capsules'

            self.show_games(
                list(
                    self.games
                ),
                False,
            )

            assert_gallery_contract(
                'capsules',
                6,
            )

            # Return screenshot smoke to Poster.
            self.settings[
                'library_view'
            ]='posters'

            self.show_games(
                list(
                    self.games
                ),
                False,
            )

            assert_gallery_contract(
                'posters',
                7,
            )

            for key,widget in self.tuning_widgets.items():
                original=(
                    widget.values()
                    if key=='mfg_multiplier'
                    else widget.get_value()
                )

                if key=='mfg_multiplier':
                    widget.switch.set_active(not widget.switch.get_active())
                elif key=='feature_controls':
                    changed=dict(original);changed['detail']=0 if original.get('detail') else 1
                    widget.set_value(changed)
                else:
                    widget.set_value(0)

                assert (
                    self.apply_presets.get_sensitive()
                )

                if key=='mfg_multiplier':
                    widget.set_values(
                        original
                    )
                else:
                    widget.set_value(
                        original
                    )

                assert (
                    self.reset_all.text_label.get_text()
                    == 'Reset'
                )

            GLib.timeout_add(
                250,
                self.smoke_library_ready,
            )

        except Exception:
            traceback.print_exc()
            self.get_application().exit_code=1
            self.get_application().quit()

        return False

    def smoke_capture_ready(self,name,continuation):
        if getattr(self,'_smoke_captured',None)==name:
            self._smoke_captured=None
            return True
        def resume():
            self._smoke_captured=name
            return continuation()
        self.capture_when_ready(name,resume)
        return False

    def smoke_library_ready(self):
        try:
            if not self.smoke_capture_ready('gnome-library.png',self.smoke_library_ready):return False
            self.search.set_text('Cyberpunk');self.select_all(True)
            # Select all takes the supported games the search shows, and only those.
            chosen=[g for g in self.games if g['game'] in self.selected_game_ids]
            assert chosen and all('cyberpunk' in g['name'].casefold() and not g.get('blocked') for g in chosen)
            assert all(self.cards[g['game']]['check'].get_active() for g in chosen if g['game'] in self.cards)
            self.profile_group.set_active_name('nr-mfg');assert self.mode=='nr-mfg'
            game={**self.games[0],'feature_mode':'nr-mfg','profile':'NR + MFG','nr_strength':2.0,'sharpening_strength':0.5,'mfg_multiplier':2}
            # A Skynizz game carries its shared controls; without them the editor refuses to guess.
            controls=self.tuning_values(self.tuning_widgets).get('feature_controls')
            if controls is not None:game['feature_controls']=controls
            self.details(game)
            assert not self.detail_apply_settings.get_sensitive()
            assert hasattr(self,'detail_fit_page')
            # Change a control the default package offers: Skynizz replaces the legacy
            # sliders with its shared controls, so use the MFG ratio there.
            sharpening=self.detail_tuning_widgets['sharpening_strength']
            if sharpening.get_sensitive():
                sharpening.set_value(0)
                assert self.tuning_values(self.tuning_widgets)['sharpening_strength']==0.5
            else:
                before=self.tuning_values(self.tuning_widgets)['mfg_multiplier']
                self.detail_tuning_widgets['mfg_multiplier'].ratios.set_active_name('4')
                assert self.tuning_values(self.tuning_widgets)['mfg_multiplier']==before,'the library editor is untouched'
            assert self.detail_apply_settings.get_sensitive()
            GLib.timeout_add(700,self.smoke_action)
        except Exception:traceback.print_exc();self.get_application().exit_code=1;self.get_application().quit()
        return False
    def smoke_action(self):
        try:
            # Switch directly to the Features page.
            self.detail_pages.set_visible_child_name(
                'Features'
            )

            if hasattr(
                self,
                'detail_scroll',
            ):
                self.detail_scroll.get_vadjustment().set_value(
                    0
                )
            GLib.timeout_add(300,self.smoke_game_settings)
        except Exception:traceback.print_exc();self.get_application().exit_code=1;self.get_application().quit()
        return False
    def smoke_game_settings(self):
        try:
            if not self.smoke_capture_ready('gnome-game-settings.png',self.smoke_game_settings):return False
            self.show_settings();GLib.timeout_add(700,self.smoke_settings)
        except Exception:traceback.print_exc();self.get_application().exit_code=1;self.get_application().quit()
        return False
    def smoke_settings(self):
        try:
            if not self.smoke_capture_ready('gnome-settings.png',self.smoke_settings):return False

            try:self.done_backdrop=self.snapshot_library_texture()
            except Exception:self.done_backdrop=None

            d,b,f=self.open_panel('Apply Settings',width=580,height=310,show_close=False)
            self.operation_games=self.games;self.operation_cancel=threading.Event();self.add_cancel(f);self.progress_view(b,'Applying Settings')

            progress_child=self.progress_panel.get_first_child()

            while progress_child is not None:
                assert not isinstance(
                    progress_child,
                    Gtk.ScrolledWindow,
                )

                progress_child=progress_child.get_next_sibling()

            GLib.timeout_add(500,self.smoke_progress)
        except Exception:traceback.print_exc();self.get_application().exit_code=1;self.get_application().quit()
        return False
    def smoke_progress(self):
        try:
            if not self.smoke_capture_ready('gnome-progress.png',self.smoke_progress):return False
            self.finish_progress(True,'3 games updated.',self.progress_shell.get_last_child().get_last_child());GLib.timeout_add(300,self.smoke_complete);return False
        except Exception:traceback.print_exc();self.get_application().exit_code=1
        self.get_application().quit();return False
    def smoke_complete(self):
        try:
            if not self.smoke_capture_ready('gnome-complete.png',self.smoke_complete):return False
            print('PASS: controls, tabs, settings, progress and completion; demo writes disabled',flush=True)
        except Exception:traceback.print_exc();self.get_application().exit_code=1
        self.get_application().quit();return False


class Application(Adw.Application):
    def __init__(self,options):
        super().__init__(application_id='io.github.lrnolivia.RTXForge',flags=Gio.ApplicationFlags.NON_UNIQUE if options.demo else Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.options=options;self.exit_code=0;self.pending_mode=None
        for name,gaming in (('native-game-mode',True),('desktop-mode',False)):
            action=Gio.SimpleAction.new(name,None)
            action.connect('activate',lambda *_args,gaming=gaming:self.activate_mode(gaming))
            self.add_action(action)
        support=Gio.SimpleAction.new('support-link',GLib.VariantType.new('s'))
        support.connect('activate',lambda _action,value:self.activate_support(value.get_string()))
        self.add_action(support)

    def activate_support(self,value):
        import beta_report
        link=beta_report.parse_link(value)
        if not link:return
        self.options.link=link
        if hasattr(self,'window') and not self.window.busy:
            self.activate_mode(False)
            self.window.open_support_link()

    def activate_mode(self,gaming):
        if not hasattr(self,'window'):
            self.pending_mode=gaming
            return
        if gaming:
            if getattr(self.window,'_native_game_mode',None):
                import game_mode_launcher
                try:
                    activation=game_mode_launcher.activate(ROOT)
                    threading.Thread(target=activation.wait,daemon=True,name='game-mode-activation').start()
                except (OSError,ValueError,KeyError) as error:self.window.toast(str(error))
            else:self.window.set_input_surface(True,wait_for_idle=True)
        else:
            self.window._native_game_mode_requested=False
            if getattr(self.window,'_native_game_mode',None):
                import game_mode_launcher
                try:game_mode_launcher.return_to_desktop(ROOT)
                except (OSError,ValueError,KeyError) as error:self.window.toast(str(error))
            else:self.window.present()

    def do_activate(self):
        if hasattr(self,'window'):
            self.window.present()
            return
        try:
            Gtk.IconTheme.get_for_display(
                Gdk.Display.get_default()
            ).add_search_path(
                str(ROOT/'gui/icons')
            )
            # An isolated HOME (portable builds and smoke sessions) can retain
            # the desktop's theme name without its user-installed theme files.
            # Fall back within this process; never change desktop preferences.
            # rtxForge's glyphs are chosen from Adwaita to match the Windows build;
            # pin them in this process so every machine shows the same set.
            # The desktop's icon theme is left unchanged.
            Gtk.Settings.get_default().set_property('gtk-icon-theme-name','Adwaita')
            Gtk.Window.set_default_icon_name(
                'io.github.lrnolivia.RTXForge'
            )

            provider=Gtk.CssProvider()
            provider.load_from_data(CSS)
            Gtk.StyleContext.add_provider_for_display(
                Gdk.Display.get_default(),
                provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
            )

            self.window=Window(
                self,
                self.options,
            )
            self.window.present()
            if self.pending_mode is not None:
                gaming,self.pending_mode=self.pending_mode,None
                self.activate_mode(gaming)

        except Exception:
            # In automated smoke mode a startup exception must terminate
            # the process promptly instead of leaving an empty GTK loop
            # alive until the CI timeout.
            traceback.print_exc()
            self.exit_code=1
            self.quit()
def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--provider',type=Path)
    parser.add_argument('--ui-mode',choices=['classic','new'],default=None)
    parser.add_argument('--desktop-mode',action='store_true',help='Open Desktop even in a gaming session.')
    parser.add_argument('--game-mode',action='store_true',help='Open Game Mode.')
    parser.add_argument(
        '--demo',
        action='store_true',
        help='Interactive write-disabled demo mode.',
    )
    parser.add_argument(
        '--resize-smoke',
        action='store_true',
        help=(
            'Automated six-screenshot Library resize regression test.'
        ),
    )
    parser.add_argument(
        '--smoke-test',
        action='store_true',
        help='Automated screenshot and regression smoke test.',
    )
    parser.add_argument(
        '--live-smoke',
        action='store_true',
        help=(
            'Interactive write-disabled UI smoke test with '
            'manual Progress and Done states.'
        ),
    )
    parser.add_argument(
        '--library-state-smoke',
        action='store_true',
        help=(
            'Interactive write-disabled Library matrix showing '
            'every status/action state.'
        ),
    )
    parser.add_argument(
        'link',
        nargs='?',
        help='rtxforge://support/logs from the website: opens bug reports.',
    )
    options=parser.parse_args()
    # Links come from web pages: only the exact report link is acted on.
    import beta_report
    raw,options.link=options.link,beta_report.parse_link(options.link) if options.link else None
    options.link_refused=bool(raw) and options.link is None

    if (
        options.resize_smoke
        or options.smoke_test
        or options.live_smoke
        or options.library_state_smoke
    ):
        options.demo=True
    app=Application(options)
    if not options.demo:
        app.register(None)
        if app.get_is_remote():
            if options.link:
                link='rtxforge://support/logs'+('?issue='+str(options.link['issue']) if options.link['issue'] else '')
                app.activate_action('support-link',GLib.Variant('s',link))
            else:
                gaming=options.game_mode or (gamescope_session() and not options.desktop_mode)
                app.activate_action('native-game-mode' if gaming and not options.desktop_mode else 'desktop-mode',None)
            connection=app.get_dbus_connection()
            if connection:connection.flush_sync(None)
            return 0
    result=app.run([sys.argv[0]]);return app.exit_code or result
if __name__=='__main__':sys.exit(main())
